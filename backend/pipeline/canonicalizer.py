"""Bounded Union-Find Canonicalizer with Hub-Key Circuit Breaker & Merge Audit."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import httpx

from backend.config import AppSettings, sanitize_http_url, sanitize_links_dict
from backend.ingest.base import RawItem, build_async_client, is_safe_public_url

logger = logging.getLogger("ai_pulse.pipeline.canonicalizer")

TRACKING_PARAMS = {
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_term",
    "utm_content",
    "ref",
    "s",
    "t",
    "fbclid",
    "gclid",
    "mc_cid",
    "mc_eid",
}

GITHUB_RE = re.compile(
    r"https?://(?:www\.)?github\.com/([a-zA-Z0-9_.-]+)/([a-zA-Z0-9_.-]+)",
    re.IGNORECASE,
)
ARXIV_RE = re.compile(
    r"(?:arxiv\.org/(?:abs|pdf|html)/|huggingface\.co/papers/)(\d{4}\.\d{4,5})(?:v\d+)?",
    re.IGNORECASE,
)
HF_SPACE_RE = re.compile(
    r"https?://(?:www\.)?huggingface\.co/spaces/([a-zA-Z0-9_.-]+)/([a-zA-Z0-9_.-]+)",
    re.IGNORECASE,
)
HF_MODEL_RE = re.compile(
    r"https?://(?:www\.)?huggingface\.co/([a-zA-Z0-9_.-]+)/([a-zA-Z0-9_.-]+)",
    re.IGNORECASE,
)

GITHUB_RESERVED_OWNERS = {
    "topics",
    "trending",
    "explore",
    "search",
    "features",
    "orgs",
    "settings",
    "notifications",
    "marketplace",
    "sponsors",
    "about",
    "pricing",
    "login",
    "join",
}

HF_RESERVED_PREFIXES = {
    "papers",
    "spaces",
    "datasets",
    "models",
    "blog",
    "docs",
    "tasks",
    "organizations",
    "settings",
    "join",
    "login",
}

SHORTENER_HOSTS = {"t.co", "bit.ly", "tinyurl.com", "ow.ly", "buff.ly"}

# Public infra / hub repos that must never glue unrelated projects together
PERMANENT_HUB_KEYS = {
    "github:huggingface/transformers",
    "github:pytorch/pytorch",
    "github:tensorflow/tensorflow",
    "github:openai/openai-python",
    "github:langchain-ai/langchain",
    "github:vllm-project/vllm",
    "github:ggerganov/llama.cpp",
    "github:ggml-org/llama.cpp",
    "github:comfyanonymous/comfyui",
    "github:mrdoob/three.js",
}


def normalize_url(url: str) -> str:
    """Clean tracking query params, normalize host casing, strip trailing slashes."""
    safe = sanitize_http_url(url)
    if not safe:
        return ""
    try:
        parsed = urlparse(safe)
        scheme = parsed.scheme.lower()
        netloc = parsed.netloc.lower()
        if netloc.startswith("www."):
            netloc = netloc[4:]
        path = re.sub(r"/+", "/", parsed.path or "").rstrip("/")
        filtered_qs = [
            (k, v)
            for k, v in parse_qsl(parsed.query, keep_blank_values=False)
            if k.lower() not in TRACKING_PARAMS
        ]
        query = urlencode(filtered_qs)
        return urlunparse((scheme, netloc, path, "", query, ""))
    except Exception:
        return safe


def extract_strong_key(url: str) -> str | None:
    """Extract canonical strong key: github:owner/repo | arxiv:yymm.nnnnn | hf_space:o/s | web:host/path."""
    norm = normalize_url(url)
    if not norm:
        return None

    m_arxiv = ARXIV_RE.search(norm)
    if m_arxiv:
        return f"arxiv:{m_arxiv.group(1)}"

    m_gh = GITHUB_RE.search(norm)
    if m_gh:
        owner = m_gh.group(1).lower()
        repo = m_gh.group(2).lower().rstrip(".")
        if repo.endswith(".git"):
            repo = repo[:-4]
        if owner not in GITHUB_RESERVED_OWNERS and repo not in {"", "issues", "pulls", "releases"}:
            return f"github:{owner}/{repo}"
        return None

    m_space = HF_SPACE_RE.search(norm)
    if m_space:
        return f"hf_space:{m_space.group(1).lower()}/{m_space.group(2).lower()}"

    m_model = HF_MODEL_RE.search(norm)
    if m_model:
        owner = m_model.group(1).lower()
        repo = m_model.group(2).lower()
        if owner not in HF_RESERVED_PREFIXES:
            return f"hf_model:{owner}/{repo}"

    parsed = urlparse(norm)
    host = parsed.netloc.lower()
    path = parsed.path.rstrip("/")
    # Skip generic social/aggregator homepages as strong keys
    if host in {
        "x.com",
        "twitter.com",
        "bsky.app",
        "news.ycombinator.com",
        "reddit.com",
        "old.reddit.com",
        "youtube.com",
        "youtu.be",
        "t.co",
    }:
        return None
    if path and len(path) > 1:
        return f"web:{host}{path}"
    if host.endswith(".github.io"):
        return f"web:{host}"
    return None


def _self_identity_key(item: RawItem) -> str:
    """Compute the strict self-identity key for a raw item."""
    st = item.source_type
    sid = item.source_item_id.strip().lower()
    if st == "github" and "/" in sid:
        return f"github:{sid}"
    if st in ("arxiv", "hf_paper"):
        clean_id = re.sub(r"v\d+$", "", sid)
        return f"arxiv:{clean_id}"
    if st == "hf_space" and "/" in sid:
        return f"hf_space:{sid}"
    key = extract_strong_key(item.canonical_url or item.url)
    if key:
        return key
    return f"raw:{st}:{sid}"


def _primary_target_key(item: RawItem, self_key: str) -> str | None:
    """
    Bounded edge rule: each raw_item may contribute AT MOST 1 primary target key
    (prioritizing github / arxiv / hf_space / project web page, excluding self_key).
    """
    candidates: list[str] = []
    if item.canonical_url:
        k = extract_strong_key(item.canonical_url)
        if k and k != self_key:
            candidates.append(k)
    for u in item.extracted_urls:
        k = extract_strong_key(u)
        if k and k != self_key:
            candidates.append(k)

    if not candidates:
        return None

    # Rank priority: github > arxiv > hf_space > hf_model > web
    priority = {"github": 0, "arxiv": 1, "hf_space": 2, "hf_model": 3, "web": 4}
    candidates.sort(key=lambda key: priority.get(key.split(":", 1)[0], 9))
    return candidates[0]


async def expand_short_urls(items: list[RawItem], settings: AppSettings | None = None) -> None:
    """Expand t.co / shortener URLs concurrently with a small in-memory cache (non-blocking)."""
    to_expand: set[str] = set()
    for item in items:
        for u in [item.url, item.canonical_url or "", *item.extracted_urls]:
            if not u or not u.startswith(("http://", "https://")):
                continue
            host = urlparse(u).netloc.lower()
            if host in SHORTENER_HOSTS:
                to_expand.add(u)

    if not to_expand or settings is None:
        return

    cache: dict[str, str] = {}
    sem = asyncio.Semaphore(8)

    async def _resolve(client: httpx.AsyncClient, short_url: str) -> None:
        async with sem:
            try:
                if not is_safe_public_url(short_url):
                    return
                resp = await client.head(short_url, timeout=4.0, follow_redirects=True)
                final = sanitize_http_url(str(resp.url))
                if final and final != short_url and is_safe_public_url(final):
                    cache[short_url] = final
            except Exception:
                pass

    try:
        async with build_async_client(settings, timeout=5.0) as client:
            await asyncio.gather(*(_resolve(client, u) for u in list(to_expand)[:30]), return_exceptions=True)
    except Exception:
        return

    if not cache:
        return

    for item in items:
        if item.canonical_url in cache:
            item.canonical_url = cache[item.canonical_url]
        item.extracted_urls = [cache.get(u, u) for u in item.extracted_urls]


class _UnionFind:
    def __init__(self, n: int) -> None:
        self.parent = list(range(n))

    def find(self, x: int) -> int:
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a: int, b: int) -> bool:
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return False
        if ra < rb:
            self.parent[rb] = ra
        else:
            self.parent[ra] = rb
        return True


def _title_trigrams(title: str) -> set[str]:
    clean = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", " ", (title or "").lower()).strip()
    if len(clean) < 6:
        return set()
    return {clean[i : i + 3] for i in range(len(clean) - 2)}


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    inter = len(a & b)
    if inter == 0:
        return 0.0
    return inter / float(len(a | b))


@dataclass
class CanonicalEntity:
    """Fused cross-source entity ready for Stage 1 & Stage 2 scoring."""

    canonical_id: str
    primary_title: str
    subtitle: str
    summary_combined: str
    links: dict[str, str]
    source_types: list[str]
    resonance_count: int
    resonance_timeline: list[dict[str, str]]
    raw_items: list[RawItem] = field(default_factory=list)
    keys: list[str] = field(default_factory=list)
    merge_audit: dict[str, Any] = field(default_factory=dict)
    stars: int = 0
    star_delta_24h: int = 0
    sparkline: list[int] = field(default_factory=list)
    media_thumb_path: str | None = None
    # Computed in Stage 1 / Stage 2
    score_velocity: float = 0.0
    score_pedigree: float = 0.0
    score_resonance: float = 0.0
    score_stage1: float = 0.0
    rule_penalty: float = 0.0
    track_hint: str = "creative"
    is_wildcard: bool = False
    # Enriched by Stage 2
    title_zh: str = ""
    one_liner: str = ""
    why_it_matters: list[str] = field(default_factory=list)
    mechanism_note: str = ""
    track: str = "creative"
    sub_tags: list[str] = field(default_factory=list)
    repro_difficulty: int = 3
    repro_note: str = ""
    read_time_min: int = 3
    art_seed: str = "agent"
    score_llm_algo: float = 0.0
    score_llm_creative: float = 0.0
    score_novelty: float = 0.0
    slop_penalty: float = 0.0
    score_final: float = 0.0
    llm_model_used: str = "local-heuristic-fallback"
    is_selected: bool = False


def _source_label(source_type: str) -> str:
    return {
        "github": "GitHub",
        "arxiv": "arXiv",
        "hf_paper": "HF Papers",
        "hf_space": "HF Space",
        "hn": "Hacker News",
        "rss": "Lab Blog",
        "x": "X / Bluesky",
    }.get(source_type, source_type.upper())


def _timeline_detail(item: RawItem) -> str:
    st = item.source_type
    m = item.metrics
    if st == "github":
        delta = int(m.get("star_delta_24h") or 0)
        stars = int(m.get("stars") or 0)
        if delta > 0:
            return f"开源仓库 24h 暴涨 +{delta} ★（累计 {stars} ★）"
        return f"GitHub 热门仓库（累计 {stars} ★）"
    if st == "hf_paper":
        up = int(m.get("upvotes") or 0)
        return f"登上 HF Daily Papers（{up} upvotes）"
    if st == "hf_space":
        likes = int(m.get("likes") or 0)
        return f"上线可交互 HF Space（{likes} likes）"
    if st == "arxiv":
        cats = m.get("categories") or []
        cat_str = ", ".join(cats[:2]) if cats else "cs.AI"
        return f"arXiv 论文发布（{cat_str}）"
    if st == "hn":
        pts = int(m.get("points") or 0)
        return f"Hacker News 热议（{pts} points）"
    if st == "rss":
        return f"{item.author or '官方博客'} 发布深度文章"
    if st == "x":
        likes = int(m.get("likes") or 0)
        return f"@{item.author_handle or 'community'} 社区热议（{likes} likes）"
    return item.title[:80]


def _choose_canonical_id(keys: list[str], members: list[RawItem]) -> str:
    """Stable deterministic ID favoring github -> arxiv -> hf_space -> hash."""
    for prefix in ("github:", "arxiv:", "hf_space:", "hf_model:"):
        for k in keys:
            if k.startswith(prefix):
                clean = re.sub(r"[^a-zA-Z0-9_.-]+", "_", k.replace(":", "_").replace("/", "_"))
                return clean[:64]
    first = members[0]
    digest = hashlib.sha1(f"{first.source_type}:{first.source_item_id}".encode("utf-8")).hexdigest()[:12]
    return f"{first.source_type}_{digest}"


def _parse_iso_dt(value: str | None) -> datetime | None:
    """Parse an ISO-8601 timestamp to timezone-aware UTC datetime, or None if unparseable."""
    s = (value or "").strip()
    if not s:
        return None
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def canonicalize_items(
    raw_items: list[RawItem],
    hub_threshold: int = 4,
) -> list[CanonicalEntity]:
    """
    Bounded Union-Find Canonicalizer:
    1. Each RawItem contributes strictly: self_key + at most 1 primary_target_key.
    2. Hub-Key Circuit Breaker: any key appearing in > hub_threshold (default 4) distinct raw items
       on the same day (or in PERMANENT_HUB_KEYS) is blocked from participating in Union-Find merges.
    3. Level-3 fuzzy title dedup (3-gram Jaccard >= 0.85 within a 7-day published_at window) for
       remaining unmerged distinct-source items.
    4. Writes detailed merge_audit for reversible /api/items/{id}/split.
    """
    n = len(raw_items)
    if n == 0:
        return []

    item_keys: list[list[str]] = []
    key_doc_freq: Counter[str] = Counter()

    for item in raw_items:
        s_key = _self_identity_key(item)
        t_key = _primary_target_key(item, s_key)
        bounded_keys = [s_key]
        if t_key and t_key != s_key:
            bounded_keys.append(t_key)
        item.extracted_keys = bounded_keys
        item_keys.append(bounded_keys)
        for k in set(bounded_keys):
            key_doc_freq[k] += 1

    # Hub-Key Circuit Breaker: block any key appearing in > hub_threshold raw items
    blocked_hub_keys = {
        k
        for k, cnt in key_doc_freq.items()
        if cnt > hub_threshold or k in PERMANENT_HUB_KEYS
    }
    if blocked_hub_keys:
        logger.info("Hub-Key Circuit Breaker blocked %d keys: %s", len(blocked_hub_keys), list(blocked_hub_keys)[:5])

    uf = _UnionFind(n)
    key_to_first_idx: dict[str, int] = {}
    merge_edges_by_root_raw: list[tuple[int, int, str]] = []

    for idx, keys in enumerate(item_keys):
        for k in keys:
            if k in blocked_hub_keys or k.startswith("raw:"):
                continue
            if k in key_to_first_idx:
                prev_idx = key_to_first_idx[k]
                if uf.union(prev_idx, idx):
                    merge_edges_by_root_raw.append((prev_idx, idx, k))
            else:
                key_to_first_idx[k] = idx

    # Level-3 conservative fuzzy title dedup for distinct-source items with very high title overlap (>= 0.85)
    # strictly within a 7-day published_at window.
    trigrams = [_title_trigrams(it.title) for it in raw_items]
    parsed_dts = [_parse_iso_dt(it.published_at) for it in raw_items]
    for i in range(n):
        if len(trigrams[i]) < 8:
            continue
        for j in range(i + 1, n):
            if uf.find(i) == uf.find(j):
                continue
            if raw_items[i].source_type == raw_items[j].source_type:
                continue
            if len(trigrams[j]) < 8:
                continue
            dt_i, dt_j = parsed_dts[i], parsed_dts[j]
            if dt_i is not None and dt_j is not None:
                if abs((dt_i - dt_j).total_seconds()) > 7 * 86400:
                    continue
            sim = _jaccard(trigrams[i], trigrams[j])
            if sim >= 0.85:
                if uf.union(i, j):
                    merge_edges_by_root_raw.append((i, j, f"fuzzy_title:{sim:.2f}"))

    # Group components
    groups: dict[int, list[int]] = defaultdict(list)
    for idx in range(n):
        groups[uf.find(idx)].append(idx)

    # Map merge edges to final component root
    edges_per_group: dict[int, list[dict[str, str]]] = defaultdict(list)
    for a, b, reason_key in merge_edges_by_root_raw:
        root = uf.find(a)
        edges_per_group[root].append(
            {
                "from": f"{raw_items[a].source_type}:{raw_items[a].source_item_id}",
                "to": f"{raw_items[b].source_type}:{raw_items[b].source_item_id}",
                "key": reason_key,
            }
        )

    entities: list[CanonicalEntity] = []
    seen_cids: set[str] = set()

    for root, idxs in groups.items():
        members = [raw_items[i] for i in idxs]
        all_keys: list[str] = []
        for i in idxs:
            for k in item_keys[i]:
                if k not in all_keys and not k.startswith("raw:"):
                    all_keys.append(k)

        cid = _choose_canonical_id(all_keys, members)
        if cid in seen_cids:
            suffix = hashlib.sha1(f"{cid}:{root}".encode("utf-8")).hexdigest()[:6]
            cid = f"{cid}_{suffix}"
        seen_cids.add(cid)

        # Pick best primary title (prefer hf_paper/arxiv/github/rss over short tweet)
        title_rank = {"hf_paper": 0, "arxiv": 1, "github": 2, "hf_space": 3, "rss": 4, "hn": 5, "x": 6}
        members_by_title = sorted(members, key=lambda m: (title_rank.get(m.source_type, 9), -len(m.title)))
        primary_title = members_by_title[0].title

        # Aggregate links cleanly (strict http/https sanitization)
        links: dict[str, str] = {}
        for m in members:
            st = m.source_type
            safe_url = sanitize_http_url(m.url)
            safe_canon = sanitize_http_url(m.canonical_url or m.url)
            if st == "github" and "github" not in links and safe_url:
                links["github"] = safe_url
            elif st in ("arxiv", "hf_paper") and "arxiv" not in links and safe_canon:
                links["arxiv"] = safe_canon
            elif st == "hf_space" and "demo" not in links and safe_url:
                links["demo"] = safe_url
            elif st == "hn" and "hn" not in links and safe_url:
                links["hn"] = safe_url
                safe_story = sanitize_http_url(m.extra.get("story_url"))
                if safe_story and "web" not in links:
                    links["web"] = safe_story
            elif st == "x" and "x" not in links and safe_url:
                links["x"] = safe_url
            elif st == "rss" and "web" not in links and safe_url:
                links["web"] = safe_url

            for u in [m.canonical_url or "", *m.extracted_urls]:
                safe_u = sanitize_http_url(u)
                if not safe_u:
                    continue
                k = extract_strong_key(safe_u)
                if not k:
                    continue
                if k.startswith("github:") and "github" not in links:
                    links["github"] = f"https://github.com/{k.split(':', 1)[1]}"
                elif k.startswith("arxiv:") and "arxiv" not in links:
                    links["arxiv"] = f"https://arxiv.org/abs/{k.split(':', 1)[1]}"
                elif k.startswith("hf_space:") and "demo" not in links:
                    links["demo"] = f"https://huggingface.co/spaces/{k.split(':', 1)[1]}"
                elif k.startswith("web:") and "web" not in links:
                    links["web"] = normalize_url(safe_u)

        links = sanitize_links_dict(links)

        # Distinct source types & resonance timeline
        source_types: list[str] = []
        timeline: list[dict[str, str]] = []
        members_chrono = sorted(members, key=lambda m: m.published_at or "")
        for m in members_chrono:
            if m.source_type not in source_types:
                source_types.append(m.source_type)
            ts_str = (m.published_at or "")[11:16] or "08:00"
            timeline.append(
                {
                    "time": ts_str,
                    "source": m.source_type,
                    "label": _source_label(m.source_type),
                    "detail": _timeline_detail(m),
                }
            )

        # Build concise subtitle (e.g., "owner/repo · arXiv:2612.12345")
        sub_parts: list[str] = []
        for k in all_keys:
            if k.startswith("github:"):
                sub_parts.append(k.split(":", 1)[1])
            elif k.startswith("arxiv:"):
                sub_parts.append(f"arXiv:{k.split(':', 1)[1]}")
            elif k.startswith("hf_space:"):
                sub_parts.append(f"Space:{k.split(':', 1)[1]}")
        if not sub_parts:
            first_author = next((m.author for m in members if m.author), "")
            sub_parts.append(f"{_source_label(members[0].source_type)} · {first_author}" if first_author else _source_label(members[0].source_type))
        subtitle = " · ".join(sub_parts[:3])

        # Combine summaries for LLM context
        summary_chunks: list[str] = []
        for m in members_by_title[:3]:
            if m.summary_raw:
                summary_chunks.append(f"[{_source_label(m.source_type)}] {m.summary_raw[:800]}")
        summary_combined = "\n".join(summary_chunks)[:2200]

        # Extract GitHub stars/delta/sparkline & thumbnail
        stars = 0
        star_delta_24h = 0
        sparkline: list[int] = []
        thumb: str | None = None
        for m in members:
            if m.source_type == "github":
                stars = max(stars, int(m.metrics.get("stars") or 0))
                star_delta_24h = max(star_delta_24h, int(m.metrics.get("star_delta_24h") or 0))
                if not sparkline and isinstance(m.metrics.get("sparkline"), list):
                    sparkline = [int(x) for x in m.metrics["sparkline"]]
            elif m.source_type == "hf_paper" and stars == 0:
                stars = max(stars, int(m.metrics.get("github_stars") or 0))
            if not thumb and m.media_thumb_path:
                thumb = m.media_thumb_path

        merge_audit = {
            "raw_source_ids": [f"{m.source_type}:{m.source_item_id}" for m in members],
            "keys": all_keys,
            "merge_edges": edges_per_group.get(root, []),
            "blocked_hub_keys": [k for i in idxs for k in item_keys[i] if k in blocked_hub_keys],
        }

        entities.append(
            CanonicalEntity(
                canonical_id=cid,
                primary_title=primary_title,
                subtitle=subtitle,
                summary_combined=summary_combined,
                links=links,
                source_types=source_types,
                resonance_count=len(source_types),
                resonance_timeline=timeline,
                raw_items=members,
                keys=all_keys,
                merge_audit=merge_audit,
                stars=stars,
                star_delta_24h=star_delta_24h,
                sparkline=sparkline,
                media_thumb_path=thumb,
            )
        )

    logger.info(
        "Canonicalized %d raw items -> %d canonical entities (%d multi-source)",
        len(raw_items),
        len(entities),
        sum(1 for e in entities if e.resonance_count >= 2),
    )
    return entities
