"""X / Bluesky Signal Adapter (Tier 0: Bluesky Public AppView API $0 | Tier 1: TwitterAPI.io)."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx

from backend.config import AppSettings, load_watchlist
from backend.ingest.base import (
    BaseAdapter,
    RawItem,
    build_async_client,
    extract_urls_from_text,
    request_with_retry,
    utc_now_iso,
)

logger = logging.getLogger("ai_pulse.ingest.x")

DEFAULT_BLUESKY_QUERIES = [
    "github.com LLM",
    "arxiv.org AI",
    "huggingface.co space",
    "WebGPU threejs",
    "AI shader game",
]

# Verified public Bluesky AI builder/researcher handles (public getAuthorFeed works with $0 zero auth)
DEFAULT_BLUESKY_ACTORS = [
    "simonwillison.net",
    "emollick.bsky.social",
    "ylecun.bsky.social",
    "fchollet.bsky.social",
    "huggingface.bsky.social",
    "paperswithcode.bsky.social",
    "threejs.org",
    "nvidia.bsky.social",
]


def _extract_bsky_urls(post: dict[str, Any]) -> list[str]:
    """Extract embedded external links and facet URLs from a Bluesky post."""
    urls: list[str] = []
    record = post.get("record") or {}
    embed = post.get("embed") or {}

    # External embed card
    ext = embed.get("external") if isinstance(embed, dict) else None
    if isinstance(ext, dict) and ext.get("uri"):
        urls.append(str(ext["uri"]))

    # RecordWithMedia external embed
    media = embed.get("media") if isinstance(embed, dict) else None
    if isinstance(media, dict) and isinstance(media.get("external"), dict):
        uri = media["external"].get("uri")
        if uri:
            urls.append(str(uri))

    # Rich-text link facets
    for facet in record.get("facets") or []:
        for feat in facet.get("features") or []:
            if isinstance(feat, dict) and feat.get("uri"):
                urls.append(str(feat["uri"]))

    # Fallback regex on text
    urls.extend(extract_urls_from_text(str(record.get("text") or "")))

    dedup: list[str] = []
    seen: set[str] = set()
    for u in urls:
        if u.startswith(("http://", "https://")) and u not in seen:
            seen.add(u)
            dedup.append(u)
    return dedup


class XSocialAdapter(BaseAdapter):
    """Tier 0 Bluesky public AppView search + Tier 1 TwitterAPI.io pluggable branch."""

    adapter_key = "x"
    display_name = "X / Bluesky 信号流"

    async def _fetch_tier0_bluesky(self, client: httpx.AsyncClient) -> list[RawItem]:
        watchlist = load_watchlist()
        queries = watchlist.get("bluesky_queries") or DEFAULT_BLUESKY_QUERIES
        if not isinstance(queries, list) or not queries:
            queries = DEFAULT_BLUESKY_QUERIES

        seen_uris: set[str] = set()
        items: list[RawItem] = []

        async def _query_one(q: str) -> list[dict[str, Any]]:
            try:
                resp = await request_with_retry(
                    client,
                    "GET",
                    "https://public.api.bsky.app/xrpc/app.bsky.feed.searchPosts",
                    params={"q": q, "limit": 20, "sort": "top"},
                    retries=2,
                )
                if resp.status_code == 200:
                    return resp.json().get("posts", []) or []
                logger.debug("Bluesky query '%s' returned status %s", q, resp.status_code)
            except Exception as exc:
                logger.debug("Bluesky query '%s' failed: %s", q, exc)
            return []

        results = await asyncio.gather(*(_query_one(str(q)) for q in queries[:5]), return_exceptions=True)

        posts_pool: list[dict[str, Any]] = []
        for res in results:
            if isinstance(res, list):
                posts_pool.extend(res)

        # Fallback: Bluesky public AppView getAuthorFeed (zero auth, works when searchPosts returns 403)
        if not posts_pool:
            actors = watchlist.get("bluesky_actors") or DEFAULT_BLUESKY_ACTORS

            async def _fetch_actor(actor: str) -> list[dict[str, Any]]:
                try:
                    resp = await request_with_retry(
                        client,
                        "GET",
                        "https://public.api.bsky.app/xrpc/app.bsky.feed.getAuthorFeed",
                        params={"actor": actor, "limit": 8, "filter": "posts_no_replies"},
                        retries=2,
                    )
                    if resp.status_code == 200:
                        feed = resp.json().get("feed", []) or []
                        return [entry["post"] for entry in feed if isinstance(entry, dict) and isinstance(entry.get("post"), dict)]
                except Exception as exc:
                    logger.debug("Bluesky actor '%s' failed: %s", actor, exc)
                return []

            actor_results = await asyncio.gather(*(_fetch_actor(str(a)) for a in actors[:8]), return_exceptions=True)
            for res in actor_results:
                if isinstance(res, list):
                    posts_pool.extend(res)

        for post in posts_pool:
            uri = str(post.get("uri") or "")
            if not uri or uri in seen_uris:
                continue
            seen_uris.add(uri)

            record = post.get("record") or {}
            text = str(record.get("text") or "").strip()
            if len(text) < 25:
                continue

            urls = _extract_bsky_urls(post)
            # Prioritize posts that share concrete project/paper/demo links or strong signals
            likes = int(post.get("likeCount") or 0)
            reposts = int(post.get("repostCount") or 0)
            replies = int(post.get("replyCount") or 0)
            if not urls and (likes + reposts * 2) < 15:
                continue

            author = post.get("author") or {}
            handle = str(author.get("handle") or "bsky.user")
            display_name = str(author.get("displayName") or handle)
            rkey = uri.rsplit("/", 1)[-1]
            post_url = f"https://bsky.app/profile/{handle}/post/{rkey}"
            created_at = str(record.get("createdAt") or utc_now_iso())

            first_line = text.splitlines()[0][:140]
            items.append(
                RawItem(
                    source_type="x",
                    source_item_id=f"bsky_{rkey}_{handle[:24]}",
                    url=post_url,
                    canonical_url=urls[0] if urls else post_url,
                    title=first_line,
                    summary_raw=text[:1500],
                    author=display_name,
                    author_handle=handle,
                    published_at=created_at,
                    metrics={
                        "likes": likes,
                        "retweets": reposts,
                        "replies": replies,
                        "bookmarks": 0,
                        "platform": "bluesky",
                    },
                    extracted_urls=urls,
                    extra={"platform": "bluesky", "bsky_uri": uri},
                )
            )

        return items

    async def _fetch_tier1_twitterapi_io(self, client: httpx.AsyncClient, api_key: str) -> list[RawItem]:
        """Tier 1: TwitterAPI.io advanced_search querying Watchlist handles (past 24h original tweets)."""
        watchlist = load_watchlist()
        handles: list[str] = []
        for group in ("labs", "researchers", "builders"):
            for entry in watchlist.get(group) or []:
                if isinstance(entry, dict) and entry.get("handle"):
                    handles.append(str(entry["handle"]).lstrip("@"))

        if not handles:
            handles = ["karpathy", "DrJimFan", "OpenAI", "AnthropicAI", "GoogleDeepMind", "simonw"]

        # Chunk into compact OR queries to minimize API requests
        chunks = [handles[i : i + 10] for i in range(0, min(len(handles), 30), 10)]
        headers = {"X-API-Key": api_key}
        items: list[RawItem] = []
        seen_ids: set[str] = set()

        for chunk in chunks:
            q = "(" + " OR ".join(f"from:{h}" for h in chunk) + ") -is:reply -is:retweet"
            try:
                resp = await request_with_retry(
                    client,
                    "GET",
                    "https://api.twitterapi.io/twitter/tweet/advanced_search",
                    params={"query": q, "queryType": "Latest"},
                    headers=headers,
                    retries=2,
                )
                if resp.status_code != 200:
                    logger.warning("TwitterAPI.io returned status %s", resp.status_code)
                    continue
                tweets = resp.json().get("tweets", []) or []
                for tw in tweets:
                    tid = str(tw.get("id") or "").strip()
                    if not tid or tid in seen_ids:
                        continue
                    seen_ids.add(tid)
                    text = str(tw.get("text") or "").strip()
                    author_obj = tw.get("author") or {}
                    handle = str(author_obj.get("userName") or "x_user")
                    author_name = str(author_obj.get("name") or handle)

                    # Extract expanded URLs from entities
                    urls: list[str] = []
                    entities = tw.get("entities") or {}
                    for uobj in entities.get("urls") or []:
                        exp = uobj.get("expanded_url") or uobj.get("url")
                        if exp and exp.startswith("http"):
                            urls.append(str(exp))
                    urls.extend(extract_urls_from_text(text))

                    tweet_url = str(tw.get("url") or f"https://x.com/{handle}/status/{tid}")
                    items.append(
                        RawItem(
                            source_type="x",
                            source_item_id=f"x_{tid}",
                            url=tweet_url,
                            canonical_url=urls[0] if urls else tweet_url,
                            title=text.splitlines()[0][:140] if text else f"@{handle} post",
                            summary_raw=text[:1800],
                            author=author_name,
                            author_handle=handle,
                            published_at=str(tw.get("createdAt") or utc_now_iso()),
                            metrics={
                                "likes": int(tw.get("likeCount") or 0),
                                "retweets": int(tw.get("retweetCount") or 0),
                                "bookmarks": int(tw.get("bookmarkCount") or 0),
                                "replies": int(tw.get("replyCount") or 0),
                                "platform": "x",
                            },
                            extracted_urls=urls,
                            extra={"platform": "x", "tweet_id": tid},
                        )
                    )
            except Exception as exc:
                logger.warning("TwitterAPI.io chunk failed: %s", exc)
        return items

    async def fetch(self) -> list[RawItem]:
        x_api_key = self.settings.effective_x_api_key()
        async with build_async_client(self.settings, timeout=15.0) as client:
            if int(self.settings.x_tier) == 1 and x_api_key:
                items = await self._fetch_tier1_twitterapi_io(client, x_api_key)
                if items:
                    logger.info("XSocialAdapter (Tier 1 TwitterAPI.io) fetched %d items", len(items))
                    return items
                logger.info("Tier 1 returned 0 items; falling back to Tier 0 Bluesky")

            items = await self._fetch_tier0_bluesky(client)
            logger.info("XSocialAdapter (Tier 0 Bluesky) fetched %d items", len(items))
            return items
