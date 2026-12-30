"""Core Pipeline Logic Tests: Union-Find, Stage 1 Funnel, Stage 2 Two-Pass Gemini, MMR, Split, Lock, ZH Polish."""

from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path
from typing import Any, Callable

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.config import AppSettings
from backend.ingest.base import RawItem
from backend.pipeline.canonicalizer import CanonicalEntity, canonicalize_items
from backend.pipeline.runner import (
    STALE_LOCK_SECONDS,
    ProcessFileLock,
    _entity_to_storage_dict,
    _mmr_select_dual_track,
)
from backend.pipeline.scorer_stage1 import (
    _compute_pedigree,
    _compute_rule_penalty,
    run_stage1_funnel,
)
from backend.pipeline.scorer_stage2 import (
    _extract_json_object,
    _polish_zh_tech_text,
    run_stage2_scoring,
)
from backend.storage.repository import Repository


# ==============================================================================
# 1. Bounded Union-Find Cross-Source Merge & Hub-Key Circuit Breaker
# ==============================================================================


def test_union_find_cross_source_merge_and_transformers_hub_breaker() -> None:
    """Same GitHub/arXiv keys merge across platforms; >3 items or 'transformers' hub key NEVER glue together."""
    # Cluster 1: GitHub + arXiv + HN referencing the same project
    gh = RawItem(
        source_type="github",
        source_item_id="spark-ai/neural-voxel",
        url="https://github.com/spark-ai/neural-voxel",
        canonical_url="https://github.com/spark-ai/neural-voxel",
        title="spark-ai/neural-voxel: Real-time neural voxel physics",
        summary_raw="Paper at https://arxiv.org/abs/2612.54321",
        author="spark-ai",
        metrics={"stars": 640, "star_delta_24h": 280, "age_days": 2.0},
        extracted_urls=["https://arxiv.org/abs/2612.54321"],
    )
    arx = RawItem(
        source_type="arxiv",
        source_item_id="2612.54321",
        url="https://arxiv.org/abs/2612.54321",
        canonical_url="https://arxiv.org/abs/2612.54321",
        title="NeuralVoxel: Sparse Differentiable Voxel Physics",
        summary_raw="Official code: https://github.com/spark-ai/neural-voxel",
        author="Spark Research",
        metrics={"categories": ["cs.GR"], "has_code_link": True},
        extracted_urls=["https://github.com/spark-ai/neural-voxel"],
    )
    hn = RawItem(
        source_type="hn",
        source_item_id="99112233",
        url="https://news.ycombinator.com/item?id=99112233",
        canonical_url="https://github.com/spark-ai/neural-voxel",
        title="Show HN: NeuralVoxel – browser voxel engine",
        summary_raw="Built on WebGPU",
        author="builder1",
        metrics={"points": 180, "is_show_hn": True},
        extracted_urls=["https://github.com/spark-ai/neural-voxel"],
    )

    # Cluster 2: 4 unrelated projects sharing huggingface/transformers (>3 AND permanent hub key)
    transformers_url = "https://github.com/huggingface/transformers"
    hub_items = [
        RawItem(
            source_type="hn",
            source_item_id=f"tf_item_{i}",
            url=f"https://news.ycombinator.com/item?id=7700{i}",
            canonical_url=f"https://project-{i}.example.org/release",
            title=f"Unrelated Quantization Toolkit Alpha {i}",
            summary_raw=f"Built on top of {transformers_url}",
            author=f"author_{i}",
            metrics={"points": 80 + i * 10},
            extracted_urls=[transformers_url],
        )
        for i in range(4)
    ]

    # Cluster 3: 4 unrelated items sharing a non-permanent custom hub repo (>3 triggers dynamic breaker)
    custom_hub = "https://github.com/some-org/mega-sdk"
    dynamic_hub_items = [
        RawItem(
            source_type="rss",
            source_item_id=f"dyn_hub_{i}",
            url=f"https://blog-{i}.example.com/post-{i}",
            canonical_url=f"https://blog-{i}.example.com/post-{i}",
            title=f"Distinct Case Study Number {i} on Edge Inference",
            summary_raw=f"Uses {custom_hub}",
            author=f"lab_{i}",
            extracted_urls=[custom_hub],
        )
        for i in range(4)
    ]

    entities = canonicalize_items([gh, arx, hn, *hub_items, *dynamic_hub_items], hub_threshold=3)

    # 1 merged entity + 4 transformers items + 4 dynamic hub items = 9 distinct entities
    assert len(entities) == 9
    merged = next(e for e in entities if "neural-voxel" in e.canonical_id)
    assert merged.resonance_count == 3
    assert set(merged.source_types) == {"github", "arxiv", "hn"}
    assert "github" in merged.links and "arxiv" in merged.links and "hn" in merged.links
    assert len(merged.merge_audit["merge_edges"]) == 2

    others = [e for e in entities if e.canonical_id != merged.canonical_id]
    assert all(e.resonance_count == 1 for e in others)
    assert any("github:huggingface/transformers" in e.merge_audit.get("blocked_hub_keys", []) for e in others)
    assert any("github:some-org/mega-sdk" in e.merge_audit.get("blocked_hub_keys", []) for e in others)


# ==============================================================================
# 2. Level-3 Fuzzy Title Dedup (7-Day Window)
# ==============================================================================


def test_level3_fuzzy_title_dedup_within_7_days_merges() -> None:
    """Distinct-source items with >=0.85 title trigram Jaccard within 7 days must merge."""
    r1 = RawItem(
        source_type="arxiv",
        source_item_id="2612.80001",
        url="https://arxiv.org/abs/2612.80001",
        canonical_url="https://arxiv.org/abs/2612.80001",
        title="SparseRay: Real-Time Volumetric Neural Rendering for Dynamic Scenes",
        published_at="2026-12-28T09:00:00+00:00",
    )
    r2 = RawItem(
        source_type="x",
        source_item_id="tweet_80001",
        url="https://x.com/researcher/status/80001",
        canonical_url="https://x.com/researcher/status/80001",
        title="SparseRay: Real-Time Volumetric Neural Rendering for Dynamic Scenes!",
        published_at="2026-12-29T08:00:00+00:00",
    )

    entities = canonicalize_items([r1, r2])
    assert len(entities) == 1
    assert entities[0].resonance_count == 2
    assert any(edge["key"].startswith("fuzzy_title:") for edge in entities[0].merge_audit["merge_edges"])


def test_level3_fuzzy_title_dedup_respects_7_day_window() -> None:
    """Distinct-source items with similar titles published >7 days apart must NOT be merged."""
    old_item = RawItem(
        source_type="arxiv",
        source_item_id="2611.10001",
        url="https://arxiv.org/abs/2611.10001",
        canonical_url="https://arxiv.org/abs/2611.10001",
        title="SparseRay: Real-Time Volumetric Neural Rendering for Dynamic Scenes",
        published_at="2026-12-01T09:00:00+00:00",
    )
    new_item = RawItem(
        source_type="x",
        source_item_id="tweet_99999",
        url="https://x.com/researcher/status/99999",
        canonical_url="https://x.com/researcher/status/99999",
        title="SparseRay: Real-Time Volumetric Neural Rendering for Dynamic Scenes!",
        published_at="2026-12-29T08:00:00+00:00",
    )

    entities = canonicalize_items([old_item, new_item])
    assert len(entities) == 2, (
        "Level-3 fuzzy title dedup merged two items published 28 days apart (violates 7-day window!)"
    )


# ==============================================================================
# 3. Stage 1 Zero-Cost Funnel: Pedigree, Wildcards, Anti-Slop
# ==============================================================================


def test_stage1_hf_space_random_user_does_not_get_s_tier_pedigree() -> None:
    """Random user HF Space must NOT receive S-tier P>=90 (neither custom desc nor default HF Space summary)."""
    from backend.config import load_tier1_labs, load_watchlist

    tier1 = load_tier1_labs()
    watchlist = load_watchlist()

    # Case A: Random user Space with custom description
    space_custom = RawItem(
        source_type="hf_space",
        source_item_id="randomuser99/cool-synth",
        url="https://huggingface.co/spaces/randomuser99/cool-synth",
        canonical_url="https://huggingface.co/spaces/randomuser99/cool-synth",
        title="Cool Synth (randomuser99/cool-synth)",
        summary_raw="Audio synthesizer demo built by an independent hobbyist.",
        author="randomuser99",
        author_handle="randomuser99",
        metrics={"likes": 45, "trending_score": 12.0},
    )
    ent_custom = canonicalize_items([space_custom])[0]
    p_custom = _compute_pedigree(ent_custom, tier1, watchlist)
    assert p_custom < 70.0, f"Random HF Space got inflated Pedigree P={p_custom}"

    # Case B: Random user Space with default ArxivHFAdapter fallback summary ("Interactive Hugging Face Space...")
    space_default_desc = RawItem(
        source_type="hf_space",
        source_item_id="randomuser42/pixel-paint",
        url="https://huggingface.co/spaces/randomuser42/pixel-paint",
        canonical_url="https://huggingface.co/spaces/randomuser42/pixel-paint",
        title="Pixel Paint (randomuser42/pixel-paint)",
        summary_raw="Interactive Hugging Face Space (gradio) by randomuser42.",
        author="randomuser42",
        author_handle="randomuser42",
        metrics={"likes": 30, "trending_score": 8.0},
    )
    ent_default = canonicalize_items([space_default_desc])[0]
    p_default = _compute_pedigree(ent_default, tier1, watchlist)
    assert p_default < 70.0, (
        f"BUG: Random user HF Space with default 'Interactive Hugging Face Space' summary "
        f"received S-tier Pedigree P={p_default}!"
    )


def test_stage1_wildcards_survive_when_high_pedigree_dominates() -> None:
    """At least 5 low-P high-V grassroots wildcards must survive even when high-P lab items fill regular slots."""
    raws: list[RawItem] = []

    # 20 high-Pedigree S-tier lab items (P=96, moderate V) in Track A (algorithmic)
    for i in range(20):
        raws.append(
            RawItem(
                source_type="arxiv",
                source_item_id=f"2612.20{i:03d}",
                url=f"https://arxiv.org/abs/2612.20{i:03d}",
                canonical_url=f"https://arxiv.org/abs/2612.20{i:03d}",
                title=f"OpenAI DeepMind Scaling Law Study {i} on Transformer Attention",
                summary_raw="Google DeepMind and OpenAI study transformer attention scaling laws and convergence.",
                author="Google DeepMind",
                author_handle="GoogleDeepMind",
                metrics={"categories": ["cs.LG"], "has_code_link": True},
            )
        )

    # 8 low-Pedigree (independent author, P=42) high-Velocity GitHub algorithmic kernel breakouts
    for i in range(8):
        raws.append(
            RawItem(
                source_type="github",
                source_item_id=f"indiedev{i}/fast-cuda-attention-{i}",
                url=f"https://github.com/indiedev{i}/fast-cuda-attention-{i}",
                canonical_url=f"https://github.com/indiedev{i}/fast-cuda-attention-{i}",
                title=f"FastKernel-{i}: Sparse FP4 CUDA Triton Attention Kernel for Transformer Inference",
                summary_raw="Independent CUDA Triton quantization kernel for speculative decoding and KV-cache compression.",
                author=f"indiedev{i}",
                author_handle=f"indiedev{i}",
                metrics={"stars": 180 + i * 20, "star_delta_24h": 70 + i * 10, "age_days": 2.0},
            )
        )

    entities = canonicalize_items(raws)
    # Give Track A only 10 regular slots + 6 wildcard slots so high-P items dominate regular slots
    candidates = run_stage1_funnel(
        entities,
        track_a_regular=10,
        track_a_wildcards=6,
        track_b_regular=10,
        track_b_wildcards=6,
    )

    wildcards = [e for e in candidates if e.is_wildcard]
    assert len(wildcards) >= 5, f"Expected >=5 low-P high-V wildcards to survive, got {len(wildcards)}"
    assert all(w.score_pedigree < 65.0 for w in wildcards)


def test_stage1_anti_slop_leaderboard_and_awesome_penalties() -> None:
    """Verify Anti-Slop penalizes HF Space leaderboards and filters awesome-* / curated prompt lists."""
    awesome_raw = RawItem(
        source_type="github",
        source_item_id="spammer/awesome-ai-prompts",
        url="https://github.com/spammer/awesome-ai-prompts",
        canonical_url="https://github.com/spammer/awesome-ai-prompts",
        title="awesome-ai-prompts: Curated list of 1000 prompts and interview questions",
        summary_raw="A curated list and prompt collection roadmap for ChatGPT clone.",
        author="spammer",
        metrics={"stars": 1200, "star_delta_24h": 300, "age_days": 2.0},
    )
    leaderboard_raw = RawItem(
        source_type="hf_space",
        source_item_id="someorg/open-llm-leaderboard",
        url="https://huggingface.co/spaces/someorg/open-llm-leaderboard",
        canonical_url="https://huggingface.co/spaces/someorg/open-llm-leaderboard",
        title="Open LLM Leaderboard Arena",
        summary_raw="Static leaderboard and chatbot arena rankings.",
        author="someorg",
        metrics={"likes": 500, "trending_score": 50.0},
    )
    legit_raw = RawItem(
        source_type="github",
        source_item_id="real-lab/sparse-kernel",
        url="https://github.com/real-lab/sparse-kernel",
        canonical_url="https://github.com/real-lab/sparse-kernel",
        title="SparseKernel: Triton FP8 KV-Cache Engine",
        summary_raw="High-throughput Triton attention kernel with benchmarks.",
        author="real-lab",
        metrics={"stars": 420, "star_delta_24h": 120, "age_days": 3.0},
    )

    entities = canonicalize_items([awesome_raw, leaderboard_raw, legit_raw])
    by_key = {e.canonical_id: e for e in entities}

    awesome_ent = next(e for e in entities if "awesome-ai-prompts" in e.canonical_id)
    lb_ent = next(e for e in entities if "leaderboard" in e.canonical_id)
    legit_ent = next(e for e in entities if "sparse-kernel" in e.canonical_id)

    assert _compute_rule_penalty(awesome_ent) >= 35.0
    assert _compute_rule_penalty(lb_ent) >= 28.0
    assert _compute_rule_penalty(legit_ent) == 0.0

    # awesome-* with penalty >= 35 must be dropped by Stage 1 funnel
    survivors = run_stage1_funnel(entities)
    survivor_ids = {e.canonical_id for e in survivors}
    assert awesome_ent.canonical_id not in survivor_ids
    assert legit_ent.canonical_id in survivor_ids


# ==============================================================================
# 4. Stage 2 Two-Pass Gemini Funnel, 503 Failover, Malformed JSON Salvage
# ==============================================================================


def _make_gemini_response(payload_text: str, prompt_tok: int = 200, cand_tok: int = 120) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "candidates": [{"content": {"parts": [{"text": payload_text}]}}],
            "usageMetadata": {"promptTokenCount": prompt_tok, "candidatesTokenCount": cand_tok},
        },
    )


def test_stage2_two_pass_gemini_funnel_over_32_candidates(
    make_canonical_entity: Callable[..., CanonicalEntity],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When >32 candidates enter Stage 2, Pass 1 compact triage runs (10/batch), then Pass 2 deep synthesis on Top N."""
    candidates = [
        make_canonical_entity(
            canonical_id=f"cand_{i:02d}",
            primary_title=f"AI Breakthrough Project {i}",
            score_velocity=50.0 + (i % 40),
            score_pedigree=60.0,
            score_resonance=40.0,
        )
        for i in range(36)
    ]
    settings = AppSettings(
        llm_provider="gemini",
        gemini_api_key="test-gemini-key-123456",
        gemini_model="gemini-3-flash-preview",
        daily_limit=16,
    )

    triage_batch_sizes: list[int] = []
    synthesis_batch_sizes: list[int] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        sys_txt = body["systemInstruction"]["parts"][0]["text"]
        user_txt = body["contents"][0]["parts"][0]["text"]
        # Extract JSON array payload after the prompt header line
        arr_start = user_txt.index("\n[") + 1
        batch_items = json.loads(user_txt[arr_start:])

        if "初筛评委" in sys_txt:
            triage_batch_sizes.append(len(batch_items))
            out_items = [
                {
                    "canonical_id": it["canonical_id"],
                    "track": "algorithmic" if int(it["canonical_id"].split("_")[1]) % 2 == 0 else "creative",
                    "algorithmic_depth": 8.5,
                    "creative_fun_factor": 7.5,
                    "slop_penalty": 0.0,
                }
                for it in batch_items
            ]
            return _make_gemini_response(json.dumps({"items": out_items}), prompt_tok=150, cand_tok=80)
        else:
            synthesis_batch_sizes.append(len(batch_items))
            out_items = [
                {
                    "canonical_id": it["canonical_id"],
                    "title_zh": f"深度中文标题：{it['canonical_id']}",
                    "one_liner": f"这是一条通过 Pass 2 深度中文合成生成的简介 {it['canonical_id']}。",
                    "why_it_matters": ["突破点一", "突破点二", "突破点三"],
                    "mechanism_note": "采用稀疏路由机制实现高速推理。",
                    "track": "hybrid",
                    "sub_tags": ["架构创新", "推理加速"],
                    "repro_difficulty": 2,
                    "repro_note": "单卡可复现",
                    "read_time_min": 3,
                    "art_seed": "kernel",
                    "algorithmic_depth": 8.8,
                    "creative_fun_factor": 8.2,
                    "slop_penalty": 0.0,
                }
                for it in batch_items
            ]
            return _make_gemini_response(json.dumps({"items": out_items}), prompt_tok=300, cand_tok=250)

    import backend.pipeline.scorer_stage2 as s2_mod

    monkeypatch.setattr(
        s2_mod,
        "build_async_client",
        lambda s, timeout=65.0, headers=None: httpx.AsyncClient(transport=httpx.MockTransport(_handler)),
    )

    metrics = asyncio.run(run_stage2_scoring(candidates, settings=settings, batch_size=5))

    # 36 candidates -> Pass 1 in batches of 10: [10, 10, 10, 6]
    assert sorted(triage_batch_sizes, reverse=True) == [10, 10, 10, 6]
    # deep_cap = max(24, daily_limit + 10) = 26 -> Pass 2 in batches of 5: [5, 5, 5, 5, 5, 1]
    assert sorted(synthesis_batch_sizes, reverse=True) == [5, 5, 5, 5, 5, 1]
    assert sum(synthesis_batch_sizes) == 26
    assert metrics.model_used == "gemini-3-flash-preview"
    assert metrics.prompt_tokens > 0 and metrics.completion_tokens > 0 and metrics.est_cost_cny > 0

    deep_scored = [c for c in candidates if c.llm_model_used == "gemini-3-flash-preview"]
    triage_only = [c for c in candidates if c.llm_model_used == "triage-only"]
    assert len(deep_scored) == 26
    assert len(triage_only) == 10
    assert all(c.title_zh.startswith("深度中文标题：") for c in deep_scored)


def test_stage2_gemini_503_failover_to_flash_lite(
    make_canonical_entity: Callable[..., CanonicalEntity],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When primary model returns HTTP 503, Stage 2 must automatically fail over to gemini-3.5-flash-lite."""
    candidates = [make_canonical_entity(canonical_id=f"failover_{i}") for i in range(3)]
    settings = AppSettings(
        llm_provider="gemini",
        gemini_api_key="test-key-503-failover",
        gemini_model="gemini-3-flash-preview",
    )

    called_urls: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        url_str = str(request.url)
        called_urls.append(url_str)
        if "gemini-3-flash-preview" in url_str:
            return httpx.Response(503, text="Service Unavailable: model overloaded")
        if "gemini-3.5-flash-lite" in url_str:
            items = [
                {
                    "canonical_id": c.canonical_id,
                    "title_zh": f"备灾模型生成：{c.canonical_id}",
                    "one_liner": "通过 503 自动故障转移至 flash-lite 生成。",
                    "why_it_matters": ["高可用", "稳定降级", "中文精编"],
                    "mechanism_note": "自动切换备用模型。",
                    "track": "creative",
                    "sub_tags": ["高可用"],
                    "repro_difficulty": 2,
                    "repro_note": "开箱即用",
                    "read_time_min": 2,
                    "art_seed": "agent",
                    "algorithmic_depth": 7.0,
                    "creative_fun_factor": 8.5,
                    "slop_penalty": 0.0,
                }
                for c in candidates
            ]
            return _make_gemini_response(json.dumps({"items": items}))
        return httpx.Response(404)

    import backend.pipeline.scorer_stage2 as s2_mod

    monkeypatch.setattr(
        s2_mod,
        "build_async_client",
        lambda s, timeout=65.0, headers=None: httpx.AsyncClient(transport=httpx.MockTransport(_handler)),
    )

    async def _no_sleep(_delay: float) -> None:
        return None

    monkeypatch.setattr(asyncio, "sleep", _no_sleep)

    metrics = asyncio.run(run_stage2_scoring(candidates, settings=settings))
    assert any("gemini-3-flash-preview" in u for u in called_urls)
    assert any("gemini-3.5-flash-lite" in u for u in called_urls)
    assert metrics.batches_ok == 1
    assert metrics.batches_fallback == 0
    assert all(c.title_zh.startswith("备灾模型生成：") for c in candidates)


def test_stage2_malformed_fenced_json_salvage_and_total_error_fallback(
    make_canonical_entity: Callable[..., CanonicalEntity],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Markdown-fenced/noisy JSON salvages cleanly; total garbage falls back gracefully without crashing."""
    # Unit test _extract_json_object salvage
    fenced = 'Sure! Here is the evaluation:\n```json\n{"items": [{"canonical_id": "a1"}]}\n```\nHope this helps!'
    assert _extract_json_object(fenced) == {"items": [{"canonical_id": "a1"}]}

    c1 = make_canonical_entity(canonical_id="salvage_1")
    settings = AppSettings(llm_provider="gemini", gemini_api_key="test-key-json", gemini_model="gemini-3-flash-preview")

    fenced_payload = (
        "```json\n"
        + json.dumps(
            {
                "items": [
                    {
                        "canonical_id": "salvage_1",
                        "title_zh": "成功抢救的 Markdown 围栏 JSON 标题",
                        "one_liner": "即使带围栏与废话也能无损解析。",
                        "why_it_matters": ["解析健壮", "不丢数据", "稳定输出"],
                        "mechanism_note": "正则剥离围栏并提取最外层 JSON。",
                        "track": "creative",
                        "sub_tags": ["工程健壮性"],
                        "repro_difficulty": 2,
                        "repro_note": "本地运行",
                        "read_time_min": 2,
                        "art_seed": "shader",
                        "algorithmic_depth": 6.5,
                        "creative_fun_factor": 8.4,
                        "slop_penalty": 0.0,
                    }
                ]
            },
            ensure_ascii=False,
        )
        + "\n```"
    )

    import backend.pipeline.scorer_stage2 as s2_mod

    monkeypatch.setattr(
        s2_mod,
        "build_async_client",
        lambda s, timeout=65.0, headers=None: httpx.AsyncClient(
            transport=httpx.MockTransport(lambda req: _make_gemini_response(fenced_payload))
        ),
    )

    m_ok = asyncio.run(run_stage2_scoring([c1], settings=settings))
    assert m_ok.batches_ok == 1
    assert c1.title_zh == "成功抢救的 Markdown 围栏 JSON 标题"

    # Total unparseable batch error must fall back gracefully without raising
    c2 = make_canonical_entity(canonical_id="garbage_1")
    monkeypatch.setattr(
        s2_mod,
        "build_async_client",
        lambda s, timeout=65.0, headers=None: httpx.AsyncClient(
            transport=httpx.MockTransport(lambda req: _make_gemini_response("<<<BROKEN NON JSON>>>"))
        ),
    )
    m_fb = asyncio.run(run_stage2_scoring([c2], settings=settings))
    assert m_fb.batches_fallback == 1
    assert m_fb.model_used == "local-heuristic-fallback"
    assert c2.llm_model_used == "local-heuristic-fallback"
    assert c2.score_final > 0.0 and bool(c2.title_zh)


# ==============================================================================
# 5. MMR Dual-Track Selection (hf_space <= 2 cap & track_a_ratio balance)
# ==============================================================================


def test_mmr_dual_track_hf_space_cap_and_ratio_balance(
    make_canonical_entity: Callable[..., CanonicalEntity],
    make_raw_item: Callable[..., RawItem],
) -> None:
    """MMR selection must cap hf_space <= 2 for daily_limit=16 and honor track_a_ratio."""
    pool: list[CanonicalEntity] = []

    # 10 ultra-high scoring HF Spaces in Track B (creative)
    for i in range(10):
        raw = make_raw_item(source_type="hf_space", source_item_id=f"u{i}/sp{i}", author=f"space_author_{i}")
        pool.append(
            make_canonical_entity(
                canonical_id=f"hf_space_{i}",
                raw_items=[raw],
                source_types=["hf_space"],
                track="creative",
                sub_tags=[f"TagSp{i}"],
                score_final=98.0 - i * 0.2,
            )
        )

    # 12 algorithmic items (arxiv / hf_paper)
    for i in range(12):
        src = "arxiv" if i % 2 == 0 else "hf_paper"
        raw = make_raw_item(source_type=src, source_item_id=f"2612.90{i:02d}", author=f"algo_author_{i}")
        pool.append(
            make_canonical_entity(
                canonical_id=f"algo_{i}",
                raw_items=[raw],
                source_types=[src],
                track="algorithmic",
                sub_tags=[f"AlgoTag{i}"],
                score_final=90.0 - i * 0.5,
            )
        )

    # 12 creative items (github / hn)
    for i in range(12):
        src = "github" if i % 2 == 0 else "hn"
        raw = make_raw_item(source_type=src, source_item_id=f"gh_cr_{i}", author=f"cr_author_{i}")
        pool.append(
            make_canonical_entity(
                canonical_id=f"creative_{i}",
                raw_items=[raw],
                source_types=[src],
                track="creative",
                sub_tags=[f"CrTag{i}"],
                score_final=89.0 - i * 0.5,
            )
        )

    # Balanced 50/50 split
    sel_50 = _mmr_select_dual_track(pool, daily_limit=16, track_a_ratio=50)
    assert len(sel_50) == 16
    hf_count_50 = sum(1 for e in sel_50 if e.source_types[0] == "hf_space")
    algo_count_50 = sum(1 for e in sel_50 if e.track == "algorithmic")
    creative_count_50 = sum(1 for e in sel_50 if e.track == "creative")
    assert hf_count_50 <= 2, f"hf_space cap violated: got {hf_count_50} (expected <= 2)"
    assert algo_count_50 == 8 and creative_count_50 == 8

    # Algorithmic-heavy 75/25 split
    sel_75 = _mmr_select_dual_track(pool, daily_limit=16, track_a_ratio=75)
    assert len(sel_75) == 16
    hf_count_75 = sum(1 for e in sel_75 if e.source_types[0] == "hf_space")
    algo_count_75 = sum(1 for e in sel_75 if e.track == "algorithmic")
    assert hf_count_75 <= 2
    assert algo_count_75 >= 11, f"Expected ~12 algorithmic items at track_a_ratio=75, got {algo_count_75}"


# ==============================================================================
# 6. Reversible /api/items/{id}/split (with User Data Preservation)
# ==============================================================================


def test_reversible_split_produces_two_distinct_items_and_preserves_user_data(
    client: TestClient,
    repo: Repository,
) -> None:
    """POST /api/items/{id}/split must yield 2 distinct non-splittable items AND preserve bookmark/user_note."""
    raws = [
        RawItem(
            source_type="github",
            source_item_id="split-org/twin-engine",
            url="https://github.com/split-org/twin-engine",
            canonical_url="https://github.com/split-org/twin-engine",
            title="TwinEngine: Interactive Physics Kernel",
            summary_raw="Code for https://arxiv.org/abs/2612.77777",
            author="split-org",
            metrics={"stars": 500, "star_delta_24h": 150, "age_days": 2.0},
            extracted_urls=["https://arxiv.org/abs/2612.77777"],
        ),
        RawItem(
            source_type="arxiv",
            source_item_id="2612.77777",
            url="https://arxiv.org/abs/2612.77777",
            canonical_url="https://arxiv.org/abs/2612.77777",
            title="TwinEngine: Differentiable Physics for 3D Worlds",
            summary_raw="GitHub: https://github.com/split-org/twin-engine",
            author="Split Researchers",
            metrics={"categories": ["cs.GR"], "has_code_link": True},
            extracted_urls=["https://github.com/split-org/twin-engine"],
        ),
    ]
    entities = canonicalize_items(raws)
    assert len(entities) == 1
    cid = entities[0].canonical_id

    repo.upsert_raw_items([r.to_db_dict() for r in raws])
    repo.link_raw_items_to_canonical([(cid, r.source_type, r.source_item_id) for r in raws])
    repo.save_canonical_items("2026-12-29", [_entity_to_storage_dict(entities[0], is_selected=True)])

    # Bookmark + annotate BEFORE splitting
    r_act = client.post(
        f"/api/items/{cid}/action",
        json={"is_bookmarked": True, "repro_status": "want_to_try", "user_note": "一定要复现这个物理引擎"},
    )
    assert r_act.status_code == 200

    # Split via API
    r_split = client.post(f"/api/items/{cid}/split")
    assert r_split.status_code == 200
    body = r_split.json()
    assert body["ok"] is True
    assert body["split_count"] == 2
    assert len(body["new_ids"]) == 2
    assert len(set(body["new_ids"])) == 2

    # Digest now has 2 distinct items, original ID gone, neither splittable
    digest = client.get("/api/digest", params={"date": "2026-12-29"}).json()
    items = digest["items"]
    assert len(items) == 2
    assert all(it["canonical_id"] != cid for it in items)
    assert all(it["can_split"] is False for it in items)
    assert {it["source_types"][0] for it in items} == {"github", "arxiv"}

    # User bookmark & note must NOT be silently wiped by ON DELETE CASCADE!
    vault = client.get("/api/vault").json()
    assert vault["total"] >= 1, (
        "DATA LOSS BUG: split_canonical_item() deleted parent canonical_item and wiped user_actions via ON DELETE CASCADE!"
    )
    assert any(
        it["user_action"]["is_bookmarked"] and "一定要复现这个物理引擎" in it["user_action"]["user_note"]
        for it in items
    ), "DATA LOSS BUG: User bookmark and note were lost after splitting a merged card!"


# ==============================================================================
# 7. Stale .pipeline.lock Recovery (Old mtime, Dead PID, Live PID)
# ==============================================================================


def test_stale_lockfile_old_mtime_recovered(isolated_env: dict[str, Path]) -> None:
    """Lockfile older than STALE_LOCK_SECONDS (15 min) must be cleaned up and acquired."""
    lock_path = isolated_env["lock_path"]
    lock_path.write_text("pid=12345 started=2026-12-29T01:00:00+08:00\n", encoding="utf-8")
    old_ts = time.time() - (STALE_LOCK_SECONDS + 120)
    os.utime(lock_path, (old_ts, old_ts))

    lock = ProcessFileLock(lock_path)
    try:
        assert lock.acquire() is True
        assert f"pid={os.getpid()}" in lock_path.read_text(encoding="utf-8")
    finally:
        lock.release()
    assert not lock_path.exists()


def test_stale_lockfile_dead_pid_recent_mtime_recovered(isolated_env: dict[str, Path]) -> None:
    """Lockfile left behind by a crashed process (dead PID, recent mtime) should recover without a 15-min lockout."""
    lock_path = isolated_env["lock_path"]
    # PID 99999999 does not exist on Windows
    lock_path.write_text("pid=99999999 started=2026-12-29T07:30:00+08:00\n", encoding="utf-8")

    lock = ProcessFileLock(lock_path)
    try:
        acquired = lock.acquire()
        assert acquired is True, (
            "STALE LOCK BUG: ProcessFileLock only checks mtime > 900s and does not check if lock PID is dead; "
            "a crashed sync locks out the user for 15 minutes!"
        )
    finally:
        lock.release()


def test_live_lockfile_blocks_second_acquirer(isolated_env: dict[str, Path]) -> None:
    """An actively held lockfile (live PID, fresh mtime) must block a second ProcessFileLock."""
    lock_path = isolated_env["lock_path"]
    lock1 = ProcessFileLock(lock_path)
    lock2 = ProcessFileLock(lock_path)
    assert lock1.acquire() is True
    try:
        assert lock2.acquire() is False
    finally:
        lock1.release()
    assert not lock_path.exists()


# ==============================================================================
# 8. Chinese Post-Processor (_polish_zh_tech_text)
# ==============================================================================


def test_polish_zh_tech_text_terminology_spacing_and_title_cleanup() -> None:
    """Verify _polish_zh_tech_text fixes MT artifacts, CJK-Latin spacing, punctuation, and owner/ prefixes."""
    raw_body = "这款AI 代理评测线束解决了大语言模型 (LLM)的标记偏差 ， 性能提升3倍 | trunc..."
    polished_body = _polish_zh_tech_text(raw_body, is_title=False)
    assert "评测框架" in polished_body and "线束" not in polished_body
    assert "AI 智能体" in polished_body and "AI 代理" not in polished_body
    assert "Token 偏差" in polished_body and "标记偏差" not in polished_body
    assert "大语言模型 (LLM)" not in polished_body and "LLM" in polished_body
    assert "性能提升 3 倍" in polished_body
    assert " ， " not in polished_body
    assert polished_body.endswith("。")

    raw_title = "erfanzar/inferrax：基于3DGS的高速推理引擎..."
    polished_title = _polish_zh_tech_text(raw_title, is_title=True)
    assert polished_title == "inferrax：基于 3DGS 的高速推理引擎"
