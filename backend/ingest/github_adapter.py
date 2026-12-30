"""GitHub Breakout Search, Daily Trending Scraper, Star Snapshot Delta, and Thumbnail Caching."""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from bs4 import BeautifulSoup

from backend.config import AppSettings
from backend.ingest.base import (
    BaseAdapter,
    RawItem,
    build_async_client,
    download_thumbnail,
    extract_urls_from_text,
    request_with_retry,
    utc_now_iso,
)
from backend.storage.repository import Repository, today_date_str

logger = logging.getLogger("ai_pulse.ingest.github")

GITHUB_HTML_CACHE_MAX_ENTRIES = 250
_GITHUB_REPO_URL_RE = re.compile(r"github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)", re.IGNORECASE)


def normalize_github_repo_key(repo_or_url: str, repo_name: str | None = None) -> str:
    """Normalize a GitHub 'owner/repo' string or URL into lowercase 'owner/repo'."""
    if repo_name is not None:
        owner = str(repo_or_url or "").strip().strip("/")
        name = str(repo_name or "").strip().strip("/").removesuffix(".git")
        if owner and name:
            return f"{owner.lower()}/{name.lower()}"
        return ""
    raw = str(repo_or_url or "").strip()
    if not raw:
        return ""
    m = _GITHUB_REPO_URL_RE.search(raw)
    if m:
        owner, name = m.group(1), m.group(2).removesuffix(".git")
        return f"{owner.lower()}/{name.lower()}"
    parts = [p for p in raw.strip("/").split("/") if p]
    if len(parts) >= 2:
        return f"{parts[0].lower()}/{parts[1].removesuffix('.git').lower()}"
    return raw.lower()


def normalize_github_url(url: str) -> str:
    """Normalize a GitHub page URL to lowercase without trailing slash or fragment."""
    cleaned = str(url or "").strip().split("#", 1)[0].rstrip("/")
    return cleaned.lower()


def lookup_github_html(
    html_cache: dict[str, str] | None,
    *,
    repo_key: str = "",
    url: str = "",
) -> str | None:
    """Return cached GitHub HTML by normalized 'owner/repo' key or URL, or None on miss."""
    if not html_cache:
        return None
    norm_key = normalize_github_repo_key(repo_key or url)
    if norm_key:
        hit = html_cache.get(norm_key)
        if hit is not None:
            return hit
        canonical_url_key = f"https://github.com/{norm_key}"
        hit = html_cache.get(canonical_url_key)
        if hit is not None:
            return hit
    if url:
        norm_url = normalize_github_url(url)
        if norm_url:
            return html_cache.get(norm_url)
    return None


def cache_github_html(
    html_cache: dict[str, str] | None,
    *,
    repo_key: str = "",
    url: str = "",
    html: str = "",
    max_entries: int = GITHUB_HTML_CACHE_MAX_ENTRIES,
) -> None:
    """Store fetched GitHub HTML under normalized 'owner/repo' and URL keys with a size cap."""
    if html_cache is None or not html:
        return
    keys: list[str] = []
    norm_key = normalize_github_repo_key(repo_key or url)
    if norm_key:
        keys.append(norm_key)
        keys.append(f"https://github.com/{norm_key}")
    if url:
        norm_url = normalize_github_url(url)
        if norm_url and norm_url not in keys:
            keys.append(norm_url)

    cap = max(2, int(max_entries))
    for k in keys:
        if k not in html_cache:
            while len(html_cache) >= cap:
                try:
                    oldest_key = next(iter(html_cache))
                    del html_cache[oldest_key]
                except StopIteration:
                    break
        html_cache[k] = html

SLOP_NAME_PATTERNS = (
    "awesome-",
    "-awesome",
    "awesome_",
    "curated-list",
    "roadmap",
    "interview-question",
    "prompts-list",
    "free-programming-books",
    "public-apis",
)

SLOP_DESC_PATTERNS = (
    "a curated list of",
    "curated list of",
    "awesome list",
    "collection of awesome",
    "interview questions",
    "study roadmap",
    "免费教程",
    "公众号",
)

AI_DOMAIN_KEYWORDS = (
    "ai",
    "llm",
    "gpt",
    "claude",
    "gemini",
    "deepseek",
    "qwen",
    "agent",
    "mcp",
    "rag",
    "diffusion",
    "gaussian",
    "3dgs",
    "3d",
    "webgl",
    "webgpu",
    "shader",
    "game",
    "voxel",
    "blender",
    "transformer",
    "cuda",
    "triton",
    "vllm",
    "inference",
    "pytorch",
    "neural",
    "vision",
    "multimodal",
    "world model",
    "robotics",
    "tts",
    "asr",
    "video",
    "comfyui",
    "ollama",
    "lora",
    "fine-tune",
    "reasoning",
    "rlhf",
    "grpo",
    "mcts",
    "ml",
    "machine learning",
)


def _is_anti_slop_repo(full_name: str, description: str, language: str | None) -> bool:
    """Hard Stage-0/Stage-1 filter for awesome-* / curated lists without real code."""
    name_low = (full_name or "").lower()
    desc_low = (description or "").lower()
    if any(p in name_low for p in SLOP_NAME_PATTERNS):
        return True
    if language is None and any(p in desc_low for p in SLOP_DESC_PATTERNS):
        return True
    if any(p in desc_low for p in SLOP_DESC_PATTERNS) and len(desc_low) < 120:
        return True
    return False


def _is_ai_relevant(full_name: str, description: str, topics: list[str]) -> bool:
    blob = f"{full_name} {description} {' '.join(topics)}".lower()
    for kw in AI_DOMAIN_KEYWORDS:
        if len(kw) <= 3:
            if re.search(rf"(?<![a-z0-9]){re.escape(kw)}(?![a-z0-9])", blob):
                return True
        elif kw in blob:
            return True
    return False


def _parse_int(text: str) -> int:
    cleaned = re.sub(r"[^\d]", "", text or "")
    return int(cleaned) if cleaned else 0


class GitHubAdapter(BaseAdapter):
    """Fetches GitHub breakout AI repos, active pushed repos, and daily trending."""

    adapter_key = "github"
    display_name = "GitHub 飙升与 Trending"

    def __init__(
        self,
        settings: AppSettings,
        repo: Repository | None = None,
        html_cache: dict[str, str] | None = None,
    ) -> None:
        super().__init__(settings)
        self.repo = repo or Repository()
        self.html_cache = html_cache

    def _github_headers(self) -> dict[str, str]:
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        token = self.settings.effective_github_token()
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    async def _search_repos(
        self,
        client: httpx.AsyncClient,
        query: str,
        sort: str = "stars",
        per_page: int = 30,
    ) -> list[dict[str, Any]]:
        url = "https://api.github.com/search/repositories"
        params = {"q": query, "sort": sort, "order": "desc", "per_page": per_page}
        try:
            resp = await request_with_retry(
                client,
                "GET",
                url,
                params=params,
                headers=self._github_headers(),
                retries=2,
            )
            if resp.status_code == 200:
                data = resp.json()
                return data.get("items", []) or []
            logger.warning("GitHub search status %s for query '%s'", resp.status_code, query)
        except Exception as exc:
            logger.warning("GitHub search failed for '%s': %s", query, exc)
        return []

    async def _scrape_trending(self, client: httpx.AsyncClient) -> list[dict[str, Any]]:
        """Scrape https://github.com/trending?since=daily via BeautifulSoup."""
        results: list[dict[str, Any]] = []
        try:
            resp = await request_with_retry(
                client,
                "GET",
                "https://github.com/trending?since=daily",
                retries=2,
                headers={"Accept": "text/html,application/xhtml+xml"},
            )
            if resp.status_code != 200:
                return []
            soup = BeautifulSoup(resp.text, "html.parser")
            for article in soup.select("article.Box-row"):
                h2 = article.select_one("h2 a")
                if not h2:
                    continue
                href = (h2.get("href") or "").strip()
                parts = [p for p in href.strip("/").split("/") if p]
                if len(parts) < 2:
                    continue
                full_name = f"{parts[0]}/{parts[1]}"
                desc_el = article.select_one("p")
                description = desc_el.get_text(" ", strip=True) if desc_el else ""
                lang_el = article.select_one('[itemprop="programmingLanguage"]')
                language = lang_el.get_text(strip=True) if lang_el else None

                # Stars & stars today
                total_stars = 0
                forks = 0
                star_links = article.select("a.Link--muted")
                if len(star_links) >= 1:
                    total_stars = _parse_int(star_links[0].get_text())
                if len(star_links) >= 2:
                    forks = _parse_int(star_links[1].get_text())

                stars_today = 0
                today_el = article.select_one("span.d-inline-block.float-sm-right")
                if today_el:
                    stars_today = _parse_int(today_el.get_text())

                results.append(
                    {
                        "full_name": full_name,
                        "html_url": f"https://github.com/{full_name}",
                        "description": description,
                        "language": language,
                        "stargazers_count": total_stars,
                        "forks_count": forks,
                        "open_issues_count": 0,
                        "stars_today_scraped": stars_today,
                        "created_at": utc_now_iso(),
                        "pushed_at": utc_now_iso(),
                        "topics": [],
                        "homepage": "",
                        "from_trending": True,
                    }
                )
        except Exception as exc:
            logger.warning("GitHub trending scrape failed: %s", exc)
        return results

    async def _graphql_delta_24h(
        self,
        client: httpx.AsyncClient,
        owner: str,
        name: str,
    ) -> int | None:
        """Query last 100 stargazers timestamps via GraphQL when GITHUB_TOKEN is set."""
        token = self.settings.effective_github_token()
        if not token:
            return None
        query = """
        query($owner: String!, $name: String!) {
          repository(owner: $owner, name: $name) {
            stargazers(last: 100) {
              edges {
                starredAt
              }
            }
          }
        }
        """
        try:
            resp = await client.post(
                "https://api.github.com/graphql",
                json={"query": query, "variables": {"owner": owner, "name": name}},
                headers=self._github_headers(),
                timeout=8.0,
            )
            if resp.status_code != 200:
                return None
            data = resp.json()
            edges = (
                data.get("data", {})
                .get("repository", {})
                .get("stargazers", {})
                .get("edges", [])
            )
            cutoff = datetime.now(timezone.utc) - timedelta(hours=24)
            count = 0
            for edge in edges:
                ts_str = edge.get("starredAt")
                if not ts_str:
                    continue
                try:
                    dt = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
                    if dt >= cutoff:
                        count += 1
                except Exception:
                    continue
            return count
        except Exception:
            return None

    async def _fetch_repo_thumbnail(
        self,
        client: httpx.AsyncClient,
        full_name: str,
        html_cache: dict[str, str] | None = None,
    ) -> str | None:
        """Fetch og:image social preview or first clean README image (5s timeout, non-blocking)."""
        slug = f"gh_{full_name.replace('/', '_')}"
        repo_url = f"https://github.com/{full_name}"
        active_cache = html_cache if html_cache is not None else self.html_cache
        try:
            html_text = lookup_github_html(active_cache, repo_key=full_name, url=repo_url)
            if html_text is None:
                resp = await client.get(
                    repo_url,
                    timeout=5.0,
                    headers={"Accept": "text/html"},
                )
                if resp.status_code != 200:
                    return None
                html_text = resp.text
                cache_github_html(
                    active_cache,
                    repo_key=full_name,
                    url=repo_url,
                    html=html_text,
                )
            soup = BeautifulSoup(html_text, "html.parser")
            og = soup.find("meta", property="og:image")
            candidates: list[str] = []
            if og and og.get("content"):
                og_url = str(og["content"]).strip()
                # ONLY use custom uploaded repo social previews (skip generic white opengraph.githubassets.com text cards)
                if "repository-images.githubusercontent.com" in og_url:
                    candidates.insert(0, og_url)

            # Look for clean README media image (skip badges & camo proxies)
            readme_article = soup.select_one("article.markdown-body")
            if readme_article:
                for img in readme_article.select("img"):
                    src = (img.get("src") or "").strip()
                    if not src or not src.startswith("https://"):
                        continue
                    low = src.lower()
                    if any(
                        bad in low
                        for bad in (
                            "camo.githubusercontent.com",
                            "shields.io",
                            "badge",
                            "img.shields",
                            "star-history",
                            "travis-ci",
                            "codecov",
                            "github.com/actions",
                            "buymeacoffee",
                            "ko-fi",
                            ".svg",
                        )
                    ):
                        continue
                    candidates.insert(0, src)
                    break

            for img_url in candidates[:2]:
                cached = await download_thumbnail(client, img_url, slug=slug, timeout=5.0)
                if cached:
                    return cached
        except Exception:
            return None
        return None

    async def fetch(self, html_cache: dict[str, str] | None = None) -> list[RawItem]:
        active_cache = html_cache if html_cache is not None else self.html_cache
        now_utc = datetime.now(timezone.utc)
        today_str = today_date_str()
        seven_days_ago = (now_utc - timedelta(days=7)).strftime("%Y-%m-%d")
        two_days_ago = (now_utc - timedelta(days=2)).strftime("%Y-%m-%d")

        merged_repos: dict[str, dict[str, Any]] = {}

        async with build_async_client(self.settings, timeout=15.0) as client:
            # Run breakout searches + active search + trending scrape concurrently
            tasks = [
                self._search_repos(
                    client,
                    f"(llm OR ai OR agent OR diffusion OR transformer) created:>={seven_days_ago} stars:>=30",
                    sort="stars",
                    per_page=30,
                ),
                self._search_repos(
                    client,
                    f"(3d OR webgpu OR game OR shader OR gaussian OR mcp) created:>={seven_days_ago} stars:>=25",
                    sort="stars",
                    per_page=25,
                ),
                self._search_repos(
                    client,
                    f"(llm OR agent OR 3dgs OR diffusion OR vllm) pushed:>={two_days_ago} stars:150..50000",
                    sort="updated",
                    per_page=25,
                ),
                self._scrape_trending(client),
            ]
            results = await asyncio.gather(*tasks, return_exceptions=True)

            for res in results:
                if isinstance(res, Exception) or not isinstance(res, list):
                    continue
                for r in res:
                    full_name = (r.get("full_name") or "").strip()
                    if not full_name:
                        continue
                    key = full_name.lower()
                    if key not in merged_repos:
                        merged_repos[key] = dict(r)
                    else:
                        # Merge trending stars_today into API metadata if both present
                        if r.get("stars_today_scraped"):
                            merged_repos[key]["stars_today_scraped"] = r["stars_today_scraped"]
                        if r.get("from_trending"):
                            merged_repos[key]["from_trending"] = True
                        if not merged_repos[key].get("homepage") and r.get("homepage"):
                            merged_repos[key]["homepage"] = r["homepage"]
                        if r.get("stargazers_count", 0) > merged_repos[key].get("stargazers_count", 0):
                            merged_repos[key]["stargazers_count"] = r["stargazers_count"]

            # Filter slop & ensure AI/Creative relevance for trending repos
            filtered: list[dict[str, Any]] = []
            for r in merged_repos.values():
                full_name = r["full_name"]
                desc = (r.get("description") or "").strip()
                lang = r.get("language")
                topics = r.get("topics") or []
                if _is_anti_slop_repo(full_name, desc, lang):
                    continue
                if r.get("from_trending") and not _is_ai_relevant(full_name, desc, topics):
                    continue
                filtered.append(r)

            # Record today's snapshots into repo_star_snapshots
            snapshots: list[dict[str, Any]] = []
            for r in filtered:
                snapshots.append(
                    {
                        "repo_full_name": r["full_name"].lower(),
                        "snapshot_date": today_str,
                        "stars": int(r.get("stargazers_count") or 0),
                        "forks": int(r.get("forks_count") or 0),
                        "open_issues": int(r.get("open_issues_count") or 0),
                        "repo_created_at": str(r.get("created_at") or utc_now_iso()),
                        "primary_lang": r.get("language"),
                    }
                )
            if snapshots:
                self.repo.record_star_snapshots(snapshots)

            # Compute 24h star delta (snapshot diff -> scraped trending -> GraphQL top candidates -> conservative age-weighted)
            graphql_candidates: list[dict[str, Any]] = []
            for r in filtered:
                full_name = r["full_name"]
                stars = int(r.get("stargazers_count") or 0)
                created_str = str(r.get("created_at") or utc_now_iso())
                try:
                    created_dt = datetime.fromisoformat(created_str.replace("Z", "+00:00"))
                    age_days = max(0.5, (now_utc - created_dt).total_seconds() / 86400.0)
                except Exception:
                    age_days = 30.0
                r["_age_days"] = round(age_days, 2)

                prev = self.repo.get_previous_star_snapshot(full_name, today_str)
                if prev is not None and stars >= int(prev["stars"]):
                    r["_delta_24h"] = max(0, stars - int(prev["stars"]))
                    r["_delta_source"] = "snapshot"
                elif r.get("stars_today_scraped"):
                    r["_delta_24h"] = int(r["stars_today_scraped"])
                    r["_delta_source"] = "trending"
                else:
                    # Conservative age-weighted estimate until GraphQL enriches top candidates
                    est = int(stars / max(1.0, age_days ** 1.15))
                    r["_delta_24h"] = max(1, min(stars, est))
                    r["_delta_source"] = "estimate"
                    graphql_candidates.append(r)

            # Use GraphQL stargazers(last: 100) for top 10 new candidates if GITHUB_TOKEN is available
            if self.settings.effective_github_token() and graphql_candidates:
                graphql_candidates.sort(key=lambda x: x["_delta_24h"], reverse=True)
                top_gql = graphql_candidates[:10]
                gql_tasks = [
                    self._graphql_delta_24h(client, *item["full_name"].split("/", 1))
                    for item in top_gql
                    if "/" in item["full_name"]
                ]
                gql_deltas = await asyncio.gather(*gql_tasks, return_exceptions=True)
                for item, g_delta in zip(top_gql, gql_deltas):
                    if isinstance(g_delta, int) and g_delta > 0:
                        item["_delta_24h"] = max(g_delta, item["_delta_24h"] if g_delta == 100 else g_delta)
                        item["_delta_source"] = "graphql"

            # Sort by breakout delta & fetch up to 15 thumbnails non-blockingly
            filtered.sort(
                key=lambda x: (x.get("_delta_24h", 0) * 2 + (x.get("stargazers_count") or 0) * 0.02),
                reverse=True,
            )
            thumb_targets = filtered[:15]
            sem = asyncio.Semaphore(5)

            async def _guarded_thumb(repo_dict: dict[str, Any]) -> tuple[str, str | None]:
                async with sem:
                    fname = await self._fetch_repo_thumbnail(
                        client,
                        repo_dict["full_name"],
                        html_cache=active_cache,
                    )
                    return repo_dict["full_name"].lower(), fname

            thumb_results = await asyncio.gather(
                *(_guarded_thumb(r) for r in thumb_targets),
                return_exceptions=True,
            )
            thumb_map: dict[str, str] = {}
            for tr in thumb_results:
                if isinstance(tr, tuple) and tr[1]:
                    thumb_map[tr[0]] = tr[1]

        # Build RawItems
        raw_items: list[RawItem] = []
        for r in filtered:
            full_name = r["full_name"]
            owner = full_name.split("/", 1)[0] if "/" in full_name else ""
            desc = (r.get("description") or "").strip()
            homepage = (r.get("homepage") or "").strip()
            topics = r.get("topics") or []

            extracted_urls: list[str] = []
            if homepage.startswith(("http://", "https://")):
                extracted_urls.append(homepage)
            extracted_urls.extend(extract_urls_from_text(desc))

            stars = int(r.get("stargazers_count") or 0)
            delta_24h = int(r.get("_delta_24h") or 0)
            sparkline = self.repo.get_star_sparkline(full_name, stars, delta_24h)

            summary_parts = [desc] if desc else []
            if r.get("language"):
                summary_parts.append(f"Language: {r['language']}")
            if topics:
                summary_parts.append("Topics: " + ", ".join(topics[:8]))

            raw_items.append(
                RawItem(
                    source_type="github",
                    source_item_id=full_name.lower(),
                    url=r.get("html_url") or f"https://github.com/{full_name}",
                    canonical_url=f"https://github.com/{full_name.lower()}",
                    title=f"{full_name}: {desc[:120]}" if desc else full_name,
                    summary_raw=" | ".join(summary_parts),
                    author=owner,
                    author_handle=owner,
                    published_at=str(r.get("pushed_at") or r.get("created_at") or utc_now_iso()),
                    metrics={
                        "stars": stars,
                        "forks": int(r.get("forks_count") or 0),
                        "open_issues": int(r.get("open_issues_count") or 0),
                        "star_delta_24h": delta_24h,
                        "age_days": float(r.get("_age_days") or 30.0),
                        "language": r.get("language") or "",
                        "from_trending": bool(r.get("from_trending")),
                        "delta_source": r.get("_delta_source", "estimate"),
                        "sparkline": sparkline,
                    },
                    extracted_urls=extracted_urls,
                    media_thumb_path=thumb_map.get(full_name.lower()),
                    extra={
                        "repo_full_name": full_name,
                        "topics": topics,
                        "homepage": homepage,
                    },
                )
            )

        logger.info("GitHubAdapter fetched %d repos (%d thumbs cached)", len(raw_items), len(thumb_map))
        return raw_items
