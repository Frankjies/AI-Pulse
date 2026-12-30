"""Unit and API smoke tests for AI Pulse backend."""

from __future__ import annotations

import asyncio
import tempfile
from pathlib import Path

from fastapi.testclient import TestClient

from backend.config import AppSettings
from backend.ingest.base import RawItem
from backend.pipeline.canonicalizer import canonicalize_items
from backend.pipeline.scorer_stage1 import run_stage1_funnel
from backend.pipeline.scorer_stage2 import run_stage2_scoring
from backend.storage.db import Database
from backend.storage.repository import Repository


def test_canonicalizer_cross_source_merge_and_hub_breaker() -> None:
    # 1. Cross-source 3-platform resonance item (GitHub + HF Paper + HN)
    r_gh = RawItem(
        source_type="github",
        source_item_id="demo-lab/prompt2world",
        url="https://github.com/demo-lab/prompt2world",
        canonical_url="https://github.com/demo-lab/prompt2world",
        title="demo-lab/prompt2world: Real-time 3DGS playable game levels",
        summary_raw="Sparse 3D Gaussian physics engine with arXiv paper https://arxiv.org/abs/2612.09876",
        author="demo-lab",
        metrics={"stars": 840, "star_delta_24h": 420, "age_days": 2.0},
        extracted_urls=["https://arxiv.org/abs/2612.09876"],
    )
    r_hf = RawItem(
        source_type="hf_paper",
        source_item_id="2612.09876",
        url="https://huggingface.co/papers/2612.09876",
        canonical_url="https://arxiv.org/abs/2612.09876",
        title="Prompt2World: Real-Time Interactive 3D Game Levels via Sparse Gaussian Physics",
        summary_raw="Code at https://github.com/demo-lab/prompt2world",
        author="Demo Research",
        metrics={"upvotes": 68},
        extracted_urls=["https://github.com/demo-lab/prompt2world"],
    )
    r_hn = RawItem(
        source_type="hn",
        source_item_id="42001234",
        url="https://news.ycombinator.com/item?id=42001234",
        canonical_url="https://github.com/demo-lab/prompt2world",
        title="Show HN: Prompt2World – Interactive 3D Game Levels in WebGPU",
        summary_raw="Built with WebGPU and 3DGS",
        author="indiehacker",
        metrics={"points": 210, "is_show_hn": True},
        extracted_urls=["https://github.com/demo-lab/prompt2world"],
    )

    # 2. Hub-Key Circuit Breaker test: 4 unrelated items all linking to the same hub key (> 3)
    hub_url = "https://github.com/common-org/shared-framework"
    hub_items = [
        RawItem(
            source_type="hn",
            source_item_id=f"hub_{i}",
            url=f"https://news.ycombinator.com/item?id=9900{i}",
            canonical_url=f"https://project-{i}.example.org/post",
            title=f"Independent Tool Number {i} built on shared framework",
            summary_raw=f"Uses {hub_url} internally",
            author=f"dev{i}",
            metrics={"points": 60 + i * 5},
            extracted_urls=[hub_url],
        )
        for i in range(4)
    ]

    entities = canonicalize_items([r_gh, r_hf, r_hn, *hub_items], hub_threshold=3)

    # Expect 1 merged entity for prompt2world + 4 separate unmerged entities for hub_items = 5 total
    assert len(entities) == 5, f"Expected 5 canonical entities, got {len(entities)}"

    merged = next((e for e in entities if "prompt2world" in e.canonical_id), None)
    assert merged is not None
    assert merged.resonance_count == 3
    assert set(merged.source_types) == {"github", "hf_paper", "hn"}
    assert "github" in merged.links and "arxiv" in merged.links and "hn" in merged.links
    assert len(merged.merge_audit.get("merge_edges", [])) == 2

    # Verify hub key was blocked and none of the 4 independent tools were glued together
    hub_entities = [e for e in entities if e.canonical_id != merged.canonical_id]
    assert all(e.resonance_count == 1 for e in hub_entities)
    assert any("github:common-org/shared-framework" in e.merge_audit.get("blocked_hub_keys", []) for e in hub_entities)


def test_stage1_stage2_and_storage_split() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        db = Database(Path(tmpdir) / "test_ai_pulse.db")
        repo = Repository(db)

        raw_items = [
            RawItem(
                source_type="github",
                source_item_id="fast-lab/flashkv-sparse",
                url="https://github.com/fast-lab/flashkv-sparse",
                canonical_url="https://github.com/fast-lab/flashkv-sparse",
                title="FlashKV-Sparse: 78% KV-Cache Memory Reduction CUDA Kernel",
                summary_raw="Custom Triton and CUDA sparse attention kernel for long-context LLM inference.",
                author="stanford",
                metrics={"stars": 950, "star_delta_24h": 310, "age_days": 3.0},
                extracted_urls=["https://arxiv.org/abs/2612.11111"],
            ),
            RawItem(
                source_type="arxiv",
                source_item_id="2612.11111",
                url="https://arxiv.org/abs/2612.11111",
                canonical_url="https://arxiv.org/abs/2612.11111",
                title="FlashKV-Sparse: Sublinear KV Cache Compression for Long-Context Transformers",
                summary_raw="Stanford NLP & MIT CSAIL propose FlashKV-Sparse.",
                author="Alice, Bob",
                metrics={"categories": ["cs.LG", "cs.CL"], "has_code_link": True},
                extracted_urls=["https://github.com/fast-lab/flashkv-sparse"],
            ),
        ]

        entities = canonicalize_items(raw_items)
        assert len(entities) == 1
        repo.upsert_raw_items([r.to_db_dict() for r in raw_items])
        repo.link_raw_items_to_canonical([(entities[0].canonical_id, r.source_type, r.source_item_id) for r in raw_items])

        candidates = run_stage1_funnel(entities)
        assert len(candidates) == 1
        assert candidates[0].score_pedigree >= 84.0
        assert candidates[0].score_resonance >= 68.0

        # Run Stage 2 in local heuristic fallback (empty API key)
        settings = AppSettings(gemini_api_key="", openai_api_key="", openai_base_url="")
        s2_metrics = asyncio.run(run_stage2_scoring(candidates, settings=settings))
        assert s2_metrics.model_used == "local-heuristic-fallback"
        assert candidates[0].score_final > 50.0

        from backend.pipeline.runner import _entity_to_storage_dict

        repo.save_canonical_items("2026-12-29", [_entity_to_storage_dict(candidates[0], is_selected=True)])
        digest = repo.get_digest(date="2026-12-29")
        assert digest["summary_stats"]["selected_count"] == 1
        assert digest["items"][0]["can_split"] is True

        # Action + FTS5 Vault test
        cid = digest["items"][0]["canonical_id"]
        act = repo.update_user_action(cid, {"is_bookmarked": True, "user_note": "复现 FlashKV CUDA kernel"})
        assert act is not None and act["is_bookmarked"] is True
        vault = repo.get_vault_items(q="FlashKV")
        assert vault["total"] == 1
        md = repo.export_vault_markdown()
        assert "FlashKV" in md

        # Split mis-merge test
        split_res = repo.split_canonical_item(cid)
        assert split_res is not None
        assert split_res["split_count"] == 2
        assert len(split_res["new_ids"]) == 2
        digest_after = repo.get_digest(date="2026-12-29")
        assert digest_after["summary_stats"]["selected_count"] == 2
        assert all(it["can_split"] is False for it in digest_after["items"])


def test_fastapi_endpoints_smoke() -> None:
    from backend.main import create_app

    app = create_app()
    client = TestClient(app)

    r_digest = client.get("/api/digest")
    assert r_digest.status_code == 200
    body = r_digest.json()
    for key in ("digest_date", "available_dates", "issue_number", "summary_stats", "items"):
        assert key in body

    r_status = client.get("/api/system/status")
    assert r_status.status_code == 200
    st = r_status.json()
    for key in ("app_version", "db_path", "total_raw_items", "today_tokens", "sources"):
        assert key in st

    r_settings = client.get("/api/system/settings")
    assert r_settings.status_code == 200
    assert "gemini_model" in r_settings.json()

    r_sync_st = client.get("/api/sync/status")
    assert r_sync_st.status_code == 200
    assert "stages" in r_sync_st.json()

    r_vault = client.get("/api/vault")
    assert r_vault.status_code == 200
    assert "items" in r_vault.json()

    r_export = client.get("/api/vault/export.md")
    assert r_export.status_code == 200
    assert "text/markdown" in r_export.headers["content-type"]


if __name__ == "__main__":
    test_canonicalizer_cross_source_merge_and_hub_breaker()
    print("[PASS] test_canonicalizer_cross_source_merge_and_hub_breaker")
    test_stage1_stage2_and_storage_split()
    print("[PASS] test_stage1_stage2_and_storage_split")
    test_fastapi_endpoints_smoke()
    print("[PASS] test_fastapi_endpoints_smoke")
    print("ALL UNIT & API SMOKE TESTS PASSED!")
