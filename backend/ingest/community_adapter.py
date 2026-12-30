"""Community Adapter: Hacker News Algolia API + Curated AI Lab & Builder RSS Feeds."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any

import feedparser
import httpx

from backend.config import AppSettings, load_feeds
from backend.ingest.base import (
    BaseAdapter,
    RawItem,
    build_async_client,
    extract_urls_from_text,
    request_with_retry,
    utc_now_iso,
)

logger = logging.getLogger("ai_pulse.ingest.community")

HN_AI_KEYWORDS = (
    "ai",
    "llm",
    "gpt",
    "claude",
    "gemini",
    "deepseek",
    "qwen",
    "mistral",
    "llama",
    "anthropic",
    "openai",
    "deepmind",
    "hugging face",
    "huggingface",
    "transformer",
    "diffusion",
    "gaussian",
    "3dgs",
    "3d",
    "webgl",
    "webgpu",
    "three.js",
    "threejs",
    "shader",
    "game",
    "voxel",
    "blender",
    "agent",
    "mcp",
    "rag",
    "cuda",
    "triton",
    "pytorch",
    "neural",
    "vision",
    "robotics",
    "inference",
    "reasoning",
    "model",
    "weights",
    "open-weights",
    "arxiv",
    "ml",
    "vllm",
    "ollama",
    "gguf",
    "world model",
    "speech",
    "tts",
    "video generation",
)


def _matches_hn_keywords(title: str, url: str) -> bool:
    blob = f"{title} {url}".lower()
    for kw in HN_AI_KEYWORDS:
        if len(kw) <= 3:
            if re.search(rf"(?<![a-z0-9]){re.escape(kw)}(?![a-z0-9])", blob):
                return True
        elif kw in blob:
            return True
    return False


def _strip_html(text: str) -> str:
    clean = re.sub(r"<[^>]+>", " ", text or "")
    return re.sub(r"\s+", " ", clean).strip()


def _parse_feed_date(entry: Any) -> str:
    for attr in ("published", "updated"):
        val = entry.get(attr)
        if val:
            try:
                dt = parsedate_to_datetime(str(val))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                return dt.astimezone(timezone.utc).isoformat(timespec="seconds")
            except Exception:
                try:
                    dt = datetime.fromisoformat(str(val).replace("Z", "+00:00"))
                    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")
                except Exception:
                    pass
    return utc_now_iso()


class CommunityAdapter(BaseAdapter):
    """Fetches high-signal Hacker News AI/Show HN stories and curated RSS feeds."""

    adapter_key = "community"
    display_name = "Hacker News + 顶级 Lab RSS"

    async def _fetch_hn(self, client: httpx.AsyncClient) -> list[RawItem]:
        items: list[RawItem] = []
        cutoff_ts = int((datetime.now(timezone.utc) - timedelta(hours=72)).timestamp())
        url = "https://hn.algolia.com/api/v1/search_by_date"
        params = {
            "tags": "story",
            "numericFilters": f"points>=40,created_at_i>{cutoff_ts}",
            "hitsPerPage": 100,
        }
        try:
            resp = await request_with_retry(client, "GET", url, params=params, retries=2)
            if resp.status_code != 200:
                logger.warning("HN Algolia returned status %s", resp.status_code)
                return []
            hits = resp.json().get("hits", []) or []
            for h in hits:
                title = (h.get("title") or "").strip()
                story_url = (h.get("url") or "").strip()
                obj_id = str(h.get("objectID") or "").strip()
                if not title or not obj_id:
                    continue
                is_show_hn = title.lower().startswith("show hn:")
                if not _matches_hn_keywords(title, story_url) and not is_show_hn:
                    continue
                # If Show HN without AI keyword, still require tech/creative/3d/game/tool relevance
                if is_show_hn and not _matches_hn_keywords(title, story_url):
                    if not any(
                        w in title.lower()
                        for w in ("browser", "engine", "visual", "editor", "cli", "local", "canvas", "audio", "gpu", "wasm")
                    ):
                        continue

                points = int(h.get("points") or 0)
                comments = int(h.get("num_comments") or 0)
                author = str(h.get("author") or "")
                hn_link = f"https://news.ycombinator.com/item?id={obj_id}"
                story_text = _strip_html(h.get("story_text") or "")

                extracted_urls: list[str] = []
                if story_url.startswith(("http://", "https://")):
                    extracted_urls.append(story_url)
                extracted_urls.extend(extract_urls_from_text(story_text))

                created_at = h.get("created_at") or utc_now_iso()
                items.append(
                    RawItem(
                        source_type="hn",
                        source_item_id=obj_id,
                        url=hn_link,
                        canonical_url=story_url or hn_link,
                        title=title,
                        summary_raw=story_text[:1200] if story_text else f"Hacker News ({points} points, {comments} comments): {title}",
                        author=author,
                        author_handle=author,
                        published_at=str(created_at),
                        metrics={
                            "points": points,
                            "comments": comments,
                            "is_show_hn": is_show_hn,
                        },
                        extracted_urls=extracted_urls,
                        extra={"story_url": story_url, "hn_url": hn_link},
                    )
                )
        except Exception as exc:
            logger.warning("HN Algolia fetch failed: %s", exc)
        return items

    async def _fetch_single_rss(
        self,
        client: httpx.AsyncClient,
        feed_cfg: dict[str, Any],
    ) -> list[RawItem]:
        feed_url = str(feed_cfg.get("url") or "").strip()
        feed_name = str(feed_cfg.get("name") or feed_url)
        if not feed_url:
            return []
        cutoff = datetime.now(timezone.utc) - timedelta(days=10)
        items: list[RawItem] = []
        try:
            resp = await request_with_retry(
                client,
                "GET",
                feed_url,
                retries=2,
                headers={"Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml"},
            )
            if resp.status_code != 200:
                return []
            parsed = feedparser.parse(resp.text)
            for entry in (parsed.entries or [])[:8]:
                link = str(entry.get("link") or "").strip()
                title = _strip_html(str(entry.get("title") or ""))
                if not link or not title:
                    continue
                pub_iso = _parse_feed_date(entry)
                try:
                    pub_dt = datetime.fromisoformat(pub_iso.replace("Z", "+00:00"))
                    if pub_dt < cutoff:
                        continue
                except Exception:
                    pass

                summary = _strip_html(str(entry.get("summary") or entry.get("description") or ""))[:1500]
                item_id = hashlib.sha1(f"{feed_name}:{link}".encode("utf-8")).hexdigest()[:16]
                extracted_urls = extract_urls_from_text(str(entry.get("summary") or ""))

                items.append(
                    RawItem(
                        source_type="rss",
                        source_item_id=item_id,
                        url=link,
                        canonical_url=link,
                        title=title,
                        summary_raw=summary,
                        author=feed_name,
                        author_handle=feed_name,
                        published_at=pub_iso,
                        metrics={
                            "feed_name": feed_name,
                            "pedigree_bonus": int(feed_cfg.get("pedigree_bonus") or 75),
                        },
                        extracted_urls=extracted_urls,
                        extra={
                            "feed_name": feed_name,
                            "track_hint": feed_cfg.get("track_hint", "algorithmic"),
                        },
                    )
                )
        except Exception as exc:
            logger.debug("RSS feed '%s' skipped: %s", feed_name, exc)
        return items

    async def fetch(self) -> list[RawItem]:
        feeds = load_feeds()
        async with build_async_client(self.settings, timeout=12.0) as client:
            hn_task = self._fetch_hn(client)
            rss_tasks = [self._fetch_single_rss(client, f) for f in feeds]
            results = await asyncio.gather(hn_task, *rss_tasks, return_exceptions=True)

        items: list[RawItem] = []
        for res in results:
            if isinstance(res, list):
                items.extend(res)

        logger.info("CommunityAdapter fetched %d items (HN + RSS)", len(items))
        return items
