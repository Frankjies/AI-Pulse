"""Stage 1 Zero-Cost Heuristic Scorer & Dual-Track Funnel with Low-P High-V Wildcards."""

from __future__ import annotations

import logging
import math
import re
from typing import Any

from backend.config import load_tier1_labs, load_watchlist
from backend.pipeline.canonicalizer import CanonicalEntity

logger = logging.getLogger("ai_pulse.pipeline.stage1")

CREATIVE_KEYWORDS = (
    "3d",
    "3dgs",
    "gaussian",
    "game",
    "webgl",
    "webgpu",
    "threejs",
    "three.js",
    "shader",
    "glsl",
    "voxel",
    "blender",
    "world",
    "interactive",
    "demo",
    "playable",
    "agent",
    "mcp",
    "cli",
    "local",
    "browser",
    "canvas",
    "audio",
    "music",
    "video",
    "voice",
    "tts",
    "comfyui",
    "show hn",
    "sandbox",
    "simulation",
    "physics",
    "godot",
    "unity",
    "unreal",
    "render",
)

ALGORITHMIC_KEYWORDS = (
    "transformer",
    "attention",
    "kv cache",
    "kv-cache",
    "sparse",
    "kernel",
    "cuda",
    "triton",
    "flashattention",
    "quantization",
    "fp4",
    "fp8",
    "moe",
    "mixture of experts",
    "reinforcement learning",
    "rlhf",
    "grpo",
    "dpo",
    "reasoning",
    "mcts",
    "diffusion",
    "flow matching",
    "autoregressive",
    "scaling law",
    "distillation",
    "speculative decoding",
    "benchmark",
    "theorem",
    "convergence",
    "pretraining",
    "inference engine",
    "vllm",
    "sglang",
    "state space",
    "mamba",
)

SLOP_KEYWORDS = (
    "awesome-",
    "curated list",
    "interview questions",
    "chatgpt clone",
    "openai wrapper",
    "prompt collection",
    "1000 prompts",
    "free course",
    "roadmap",
    "公众号",
    "引流",
)


def _compute_velocity(entity: CanonicalEntity) -> float:
    """Compute Velocity V = max_i v_i (strictly no double-counting across platforms)."""
    v_scores: list[float] = [15.0]

    for item in entity.raw_items:
        st = item.source_type
        m = item.metrics or {}
        if st == "github":
            delta = max(0, int(m.get("star_delta_24h") or 0))
            stars = max(0, int(m.get("stars") or 0))
            age_days = max(0.5, float(m.get("age_days") or 30.0))
            v_gh = 11.5 * math.log1p(delta) + 8.5 * math.log1p(delta / max(1.0, age_days ** 0.6))
            if m.get("from_trending"):
                v_gh = max(v_gh, 74.0)
            elif age_days <= 10.0 and stars >= 80:
                v_gh = max(v_gh, min(88.0, 14.0 * math.log1p(stars)))
            v_scores.append(min(100.0, v_gh))
        elif st == "hf_paper":
            upvotes = max(0, int(m.get("upvotes") or 0))
            v_hf = 21.0 * math.log1p(upvotes)
            v_scores.append(min(100.0, max(35.0, v_hf)))
        elif st == "hf_space":
            likes = max(0, int(m.get("likes") or 0))
            trending = max(0.0, float(m.get("trending_score") or 0.0))
            # Calibrated so generic spaces don't trivially saturate at V=100
            v_sp = min(84.0, max(12.5 * math.log1p(likes), 11.0 * math.log1p(trending * 1.6)))
            v_scores.append(max(36.0, v_sp))
        elif st == "hn":
            points = max(0, int(m.get("points") or 0))
            v_hn = 16.0 * math.log1p(points)
            if m.get("is_show_hn"):
                v_hn += 8.0
            v_scores.append(min(100.0, v_hn))
        elif st == "x":
            likes = max(0, int(m.get("likes") or 0))
            rts = max(0, int(m.get("retweets") or 0))
            bms = max(0, int(m.get("bookmarks") or 0))
            e_x = likes + 2.5 * rts + 3.0 * bms
            author_median = 40.0
            v_x = 28.0 * math.log1p(e_x / max(30.0, author_median)) + 5.5 * math.log1p(e_x)
            v_scores.append(min(100.0, v_x))
        elif st == "rss":
            v_scores.append(55.0)
        elif st == "arxiv":
            v_arxiv = 38.0 + (12.0 if m.get("has_code_link") else 0.0)
            v_scores.append(v_arxiv)

    return round(min(100.0, max(v_scores)), 1)


def _compute_pedigree(entity: CanonicalEntity, tier1_cfg: dict[str, Any], watchlist_cfg: dict[str, Any]) -> float:
    """Compute Team Pedigree P in [0, 100] without false-matching generic hosting URLs."""
    # Only include non-generic links (exclude huggingface.co/spaces/* & github.com hosting domains)
    safe_links = [
        u
        for k, u in entity.links.items()
        if k not in ("demo", "github", "arxiv") and "huggingface.co/spaces/" not in u.lower()
    ]
    summary_for_pedigree = re.sub(
        r"interactive hugging face space(?:\s*\([^)]*\))?",
        "",
        entity.summary_combined[:600],
        flags=re.IGNORECASE,
    )
    text_parts = [
        entity.primary_title,
        entity.subtitle,
        summary_for_pedigree,
        " ".join(safe_links),
    ]
    authors_orgs: list[str] = []
    for item in entity.raw_items:
        text_parts.append(item.author)
        text_parts.append(item.author_handle)
        authors_orgs.append(item.author.lower())
        authors_orgs.append(item.author_handle.lower())
        if item.extra.get("organization"):
            org_str = str(item.extra["organization"])
            text_parts.append(org_str)
            authors_orgs.append(org_str.lower())
    haystack = " ".join(text_parts).lower()

    best_score = 42.0  # Baseline for independent / anonymous builders

    # Exact official Hugging Face organization match only (never random user Spaces)
    if any(a.strip() in ("huggingface", "hugging face", "hf-blog") for a in authors_orgs):
        best_score = max(best_score, 92.0)

    # Check RSS feed pedigree bonus
    for item in entity.raw_items:
        bonus = item.metrics.get("pedigree_bonus")
        if isinstance(bonus, (int, float)):
            best_score = max(best_score, float(bonus))

    # Match tier1_labs.yaml (s_tier, a_tier, indie_notable)
    for tier_key in ("s_tier", "a_tier", "indie_notable"):
        block = tier1_cfg.get(tier_key)
        if not isinstance(block, dict):
            continue
        tier_score = float(block.get("score") or 60.0)
        for pat in block.get("patterns") or []:
            p_low = str(pat).strip().lower()
            if not p_low:
                continue
            if len(p_low) <= 3:
                if re.search(rf"(?<![a-z0-9]){re.escape(p_low)}(?![a-z0-9])", haystack):
                    best_score = max(best_score, tier_score)
                    break
            elif p_low in haystack:
                best_score = max(best_score, tier_score)
                break

    # Match watchlist handles
    for group in ("labs", "researchers", "builders"):
        for entry in watchlist_cfg.get(group) or []:
            if not isinstance(entry, dict):
                continue
            handle = str(entry.get("handle") or "").strip().lower()
            name = str(entry.get("name") or "").strip().lower()
            w = float(entry.get("weight") or 75.0)
            # Only match Hugging Face watchlist entry against explicit authors/orgs (never Space boilerplate)
            if handle == "huggingface" or name == "hugging face":
                if any(a.strip() in ("huggingface", "hugging face", "hf-blog") for a in authors_orgs):
                    best_score = max(best_score, w)
                continue
            if (handle and handle in haystack) or (name and len(name) >= 5 and name in haystack):
                best_score = max(best_score, w)

    # Bonus for solid open-source release with code + demo or paper
    if "github" in entity.links and ("arxiv" in entity.links or "demo" in entity.links):
        best_score = max(best_score, 66.0)

    return round(min(100.0, best_score), 1)


def _compute_resonance(entity: CanonicalEntity) -> float:
    """Compute Cross-Source Resonance R in [0, 100] with paper+code+demo bonus."""
    k = max(1, len(set(entity.source_types)))
    if k == 1:
        base = 20.0
    elif k == 2:
        base = 60.0
    elif k == 3:
        base = 85.0
    else:
        base = 100.0

    has_paper = "arxiv" in entity.links or "arxiv" in entity.source_types or "hf_paper" in entity.source_types
    has_code = "github" in entity.links or "github" in entity.source_types
    has_demo = "demo" in entity.links or "hf_space" in entity.source_types
    bonus = 15.0 if (has_paper and has_code and has_demo) else (8.0 if (has_paper and has_code) else 0.0)
    return round(min(100.0, base + bonus), 1)


def _compute_rule_penalty(entity: CanonicalEntity) -> float:
    """Zero-cost Anti-Slop rule penalty (including generic HF Space leaderboard/shell noise)."""
    blob = f"{entity.primary_title} {entity.summary_combined[:500]}".lower()
    penalty = 0.0
    for kw in SLOP_KEYWORDS:
        if kw in blob:
            penalty += 30.0
    if len(entity.primary_title.strip()) < 5:
        penalty += 15.0
    # Penalize pure leaderboard/static showcase HF Spaces that lack real code/paper substance
    if entity.source_types == ["hf_space"]:
        if any(kw in blob for kw in ("leaderboard", "arena", "myspace", "static", "chat ui", "chatbot")):
            penalty += 28.0
    return min(50.0, penalty)


def _classify_track_hint(entity: CanonicalEntity) -> tuple[str, float]:
    """Classify entity into initial Track A ('algorithmic') or Track B ('creative') + creative bonus."""
    blob = f"{entity.primary_title} {entity.subtitle} {entity.summary_combined[:800]}".lower()
    creative_hits = sum(1 for kw in CREATIVE_KEYWORDS if kw in blob)
    algo_hits = sum(1 for kw in ALGORITHMIC_KEYWORDS if kw in blob)

    # Strong source priors
    if "hf_space" in entity.source_types:
        creative_hits += 3
    if any(it.metrics.get("is_show_hn") for it in entity.raw_items):
        creative_hits += 2
    if "arxiv" in entity.source_types or "hf_paper" in entity.source_types:
        algo_hits += 2
        # cs.GR / 3D / video / game papers can bridge both tracks
        if any(
            "cs.GR" in (it.extra.get("categories") or [])
            for it in entity.raw_items
        ):
            creative_hits += 2

    creative_bonus = min(15.0, creative_hits * 3.0)
    if creative_hits >= algo_hits:
        return "creative", creative_bonus
    return "algorithmic", creative_bonus


def run_stage1_funnel(
    entities: list[CanonicalEntity],
    track_a_regular: int = 48,
    track_a_wildcards: int = 12,
    track_b_regular: int = 48,
    track_b_wildcards: int = 12,
    user_focus_topics: str = "",
) -> list[CanonicalEntity]:
    """
    Score all canonical entities at zero LLM cost and select a wide candidate pool
    (default up to 120 when LLM is active) for Stage 2 LLM triage & editorial synthesis:
      - Track A: Top N regular + low-P high-V wildcards
      - Track B: Top N regular + low-P high-V wildcards
      - Optional explicit user_focus_topics adds a gentle +8 discovery nudge (no hidden tracking).
    """
    if not entities:
        return []

    tier1_cfg = load_tier1_labs()
    watchlist_cfg = load_watchlist()
    focus_terms = [
        t.strip().lower()
        for t in re.split(r"[,，、;；\n]+", user_focus_topics or "")
        if len(t.strip()) >= 2
    ]

    track_a_pool: list[tuple[float, CanonicalEntity]] = []
    track_b_pool: list[tuple[float, CanonicalEntity]] = []

    for ent in entities:
        v = _compute_velocity(ent)
        p = _compute_pedigree(ent, tier1_cfg, watchlist_cfg)
        r = _compute_resonance(ent)
        pen = _compute_rule_penalty(ent)
        track_hint, creative_bonus = _classify_track_hint(ent)

        # Optional explicit user topic boost (capped at +8 so broad discovery is never drowned out)
        focus_bonus = 0.0
        if focus_terms:
            f_blob = f"{ent.primary_title} {ent.subtitle} {ent.summary_combined[:600]}".lower()
            if any(term in f_blob for term in focus_terms):
                focus_bonus = 8.0

        ent.score_velocity = v
        ent.score_pedigree = p
        ent.score_resonance = r
        ent.rule_penalty = pen
        ent.track_hint = track_hint

        s_pre_a = max(0.0, 0.35 * v + 0.40 * p + 0.25 * r + focus_bonus - pen)
        s_pre_b = max(0.0, 0.50 * v + 0.15 * p + 0.35 * r + creative_bonus + focus_bonus - pen)

        if pen >= 35.0:
            ent.score_stage1 = 0.0
            ent.slop_penalty = pen
            continue

        if track_hint == "algorithmic":
            ent.score_stage1 = round(s_pre_a, 1)
            track_a_pool.append((s_pre_a, ent))
        else:
            ent.score_stage1 = round(s_pre_b, 1)
            track_b_pool.append((s_pre_b, ent))

    def _select_with_wildcards(
        pool: list[tuple[float, CanonicalEntity]],
        n_regular: int,
        n_wild: int,
    ) -> list[CanonicalEntity]:
        pool.sort(key=lambda x: x[0], reverse=True)
        chosen: list[CanonicalEntity] = [e for _, e in pool[:n_regular]]
        chosen_ids = {e.canonical_id for e in chosen}

        # Wildcards: low Pedigree (P < 65), high Velocity (V) grassroots breakouts
        remaining = [e for _, e in pool[n_regular:] if e.canonical_id not in chosen_ids and e.score_pedigree < 65.0]
        remaining.sort(key=lambda e: (e.score_velocity, e.score_resonance), reverse=True)
        for w_ent in remaining[:n_wild]:
            w_ent.is_wildcard = True
            chosen.append(w_ent)
            chosen_ids.add(w_ent.canonical_id)

        # Backfill up to n_regular + n_wild if few wildcards existed
        if len(chosen) < (n_regular + n_wild):
            for _, cand in pool[n_regular:]:
                if cand.canonical_id not in chosen_ids:
                    chosen.append(cand)
                    chosen_ids.add(cand.canonical_id)
                if len(chosen) >= (n_regular + n_wild):
                    break
        return chosen

    selected_a = _select_with_wildcards(track_a_pool, track_a_regular, track_a_wildcards)
    selected_b = _select_with_wildcards(track_b_pool, track_b_regular, track_b_wildcards)

    # Deduplicate preserving order
    final_candidates: list[CanonicalEntity] = []
    seen: set[str] = set()
    for ent in (*selected_a, *selected_b):
        if ent.canonical_id not in seen:
            seen.add(ent.canonical_id)
            final_candidates.append(ent)

    logger.info(
        "Stage 1 funnel: %d entities -> %d candidates (Track A=%d, Track B=%d)",
        len(entities),
        len(final_candidates),
        len(selected_a),
        len(selected_b),
    )
    return final_candidates
