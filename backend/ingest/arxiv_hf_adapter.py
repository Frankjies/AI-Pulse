"""arXiv + Hugging Face Daily Papers + Hugging Face Trending Spaces Adapter."""

from __future__ import annotations

import asyncio
import logging
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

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

logger = logging.getLogger("ai_pulse.ingest.arxiv_hf")

ATOM_NS = {"atom": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom"}


def _clean_ws(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "")).strip()


def _strip_arxiv_version(arxiv_id: str) -> str:
    return re.sub(r"v\d+$", "", (arxiv_id or "").strip())


class ArxivHFAdapter(BaseAdapter):
    """Fetches HF Daily Papers, HF Trending Spaces, and latest arXiv AI/Graphics papers."""

    adapter_key = "hf_arxiv"
    display_name = "arXiv + HF Daily Papers & Spaces"

    async def _fetch_hf_daily_papers(self, client: httpx.AsyncClient) -> list[RawItem]:
        items: list[RawItem] = []
        try:
            resp = await request_with_retry(
                client,
                "GET",
                "https://huggingface.co/api/daily_papers",
                retries=2,
            )
            if resp.status_code != 200:
                logger.warning("HF daily papers returned status %s", resp.status_code)
                return []
            data = resp.json()
            if not isinstance(data, list):
                return []

            thumb_tasks: list[tuple[int, str, str]] = []
            for idx, entry in enumerate(data[:45]):
                paper = entry.get("paper") or {}
                arxiv_id = _strip_arxiv_version(str(paper.get("id") or ""))
                if not arxiv_id:
                    continue
                title = _clean_ws(entry.get("title") or paper.get("title") or arxiv_id)
                summary = _clean_ws(entry.get("summary") or paper.get("summary") or "")
                upvotes = int(paper.get("upvotes") or entry.get("upvotes") or 0)
                num_comments = int(entry.get("numComments") or 0)
                published = str(entry.get("publishedAt") or paper.get("publishedAt") or utc_now_iso())

                authors = [
                    a.get("name", "")
                    for a in (paper.get("authors") or [])
                    if isinstance(a, dict) and a.get("name")
                ]
                org = ""
                if isinstance(paper.get("organization"), dict):
                    org = paper["organization"].get("fullname") or paper["organization"].get("name") or ""

                extracted_urls: list[str] = [f"https://arxiv.org/abs/{arxiv_id}"]
                github_repo = paper.get("githubRepo") or entry.get("githubRepo")
                if isinstance(github_repo, str) and github_repo.startswith("http"):
                    extracted_urls.append(github_repo)
                project_page = paper.get("projectPage") or entry.get("projectPage")
                if isinstance(project_page, str) and project_page.startswith("http"):
                    extracted_urls.append(project_page)
                extracted_urls.extend(extract_urls_from_text(summary))

                thumb_url = entry.get("thumbnail") or ""
                if isinstance(thumb_url, str) and thumb_url.startswith("http") and len(thumb_tasks) < 10:
                    thumb_tasks.append((len(items), thumb_url, f"hf_paper_{arxiv_id}"))

                items.append(
                    RawItem(
                        source_type="hf_paper",
                        source_item_id=arxiv_id,
                        url=f"https://huggingface.co/papers/{arxiv_id}",
                        canonical_url=f"https://arxiv.org/abs/{arxiv_id}",
                        title=title,
                        summary_raw=summary,
                        author=", ".join(authors[:5]) if authors else org,
                        author_handle=org,
                        published_at=published,
                        metrics={
                            "upvotes": upvotes,
                            "comments": num_comments,
                            "github_stars": int(paper.get("githubStars") or 0),
                        },
                        extracted_urls=extracted_urls,
                        extra={
                            "arxiv_id": arxiv_id,
                            "organization": org,
                            "ai_keywords": paper.get("ai_keywords") or [],
                        },
                    )
                )

            if thumb_tasks:
                sem = asyncio.Semaphore(5)

                async def _dl(idx_val: int, url_val: str, slug_val: str) -> tuple[int, str | None]:
                    async with sem:
                        return idx_val, await download_thumbnail(client, url_val, slug=slug_val, timeout=5.0)

                dl_res = await asyncio.gather(
                    *(_dl(i, u, s) for i, u, s in thumb_tasks),
                    return_exceptions=True,
                )
                for r in dl_res:
                    if isinstance(r, tuple) and r[1]:
                        items[r[0]].media_thumb_path = r[1]

        except Exception as exc:
            logger.warning("HF daily papers fetch failed: %s", exc)
        return items

    async def _fetch_hf_spaces(self, client: httpx.AsyncClient) -> list[RawItem]:
        items: list[RawItem] = []
        try:
            resp = await request_with_retry(
                client,
                "GET",
                "https://huggingface.co/api/spaces",
                params={"sort": "trendingScore", "direction": "-1", "limit": 30},
                retries=2,
            )
            if resp.status_code != 200:
                logger.warning("HF spaces returned status %s", resp.status_code)
                return []
            data = resp.json()
            if not isinstance(data, list):
                return []

            for entry in data:
                space_id = str(entry.get("id") or "").strip()
                if not space_id or "/" not in space_id:
                    continue
                owner, slug = space_id.split("/", 1)
                card_data = entry.get("cardData") or {}
                title = _clean_ws(card_data.get("title") or slug.replace("-", " "))
                short_desc = _clean_ws(card_data.get("short_description") or "")
                sdk = str(entry.get("sdk") or card_data.get("sdk") or "gradio")
                likes = int(entry.get("likes") or 0)
                trending_score = float(entry.get("trendingScore") or 0.0)
                published = str(entry.get("lastModified") or entry.get("createdAt") or utc_now_iso())

                summary_parts = [short_desc] if short_desc else [f"Interactive Hugging Face Space ({sdk}) by {owner}."]
                models = entry.get("models") or []
                if models:
                    summary_parts.append("Models: " + ", ".join(str(m) for m in models[:4]))

                space_url = f"https://huggingface.co/spaces/{space_id}"
                items.append(
                    RawItem(
                        source_type="hf_space",
                        source_item_id=space_id.lower(),
                        url=space_url,
                        canonical_url=space_url.lower(),
                        title=f"{title} ({space_id})",
                        summary_raw=" | ".join(summary_parts),
                        author=owner,
                        author_handle=owner,
                        published_at=published,
                        metrics={
                            "likes": likes,
                            "trending_score": trending_score,
                            "sdk": sdk,
                        },
                        extracted_urls=extract_urls_from_text(short_desc),
                        extra={"space_id": space_id, "sdk": sdk},
                    )
                )
        except Exception as exc:
            logger.warning("HF spaces fetch failed: %s", exc)
        return items

    async def _fetch_arxiv_papers(self, client: httpx.AsyncClient) -> list[RawItem]:
        items: list[RawItem] = []
        # Smooth arXiv weekend gaps: 72h on Monday/Sunday, 48h otherwise
        now_utc = datetime.now(timezone.utc)
        window_hours = 72 if now_utc.weekday() in (0, 6) else 48
        cutoff = now_utc - timedelta(hours=window_hours)

        query = "cat:cs.AI OR cat:cs.LG OR cat:cs.CL OR cat:cs.CV OR cat:cs.GR"
        url = "https://export.arxiv.org/api/query"
        params = {
            "search_query": query,
            "sortBy": "submittedDate",
            "sortOrder": "descending",
            "start": 0,
            "max_results": 65,
        }
        try:
            resp = await request_with_retry(
                client,
                "GET",
                url,
                params=params,
                retries=2,
                backoff_base=2.0,
                headers={"Accept": "application/atom+xml"},
            )
            if resp.status_code != 200:
                logger.warning("arXiv API returned status %s", resp.status_code)
                return []

            root = ET.fromstring(resp.text)
            for entry in root.findall("atom:entry", ATOM_NS):
                raw_id_url = (entry.findtext("atom:id", default="", namespaces=ATOM_NS) or "").strip()
                match = re.search(r"(\d{4}\.\d{4,5})", raw_id_url)
                if not match:
                    continue
                arxiv_id = match.group(1)

                title = _clean_ws(entry.findtext("atom:title", default="", namespaces=ATOM_NS) or "")
                summary = _clean_ws(entry.findtext("atom:summary", default="", namespaces=ATOM_NS) or "")
                comment = _clean_ws(entry.findtext("arxiv:comment", default="", namespaces=ATOM_NS) or "")
                published_str = (entry.findtext("atom:published", default="", namespaces=ATOM_NS) or utc_now_iso()).strip()

                # Soft window filter (keep papers even if slightly older when arXiv lags)
                try:
                    pub_dt = datetime.fromisoformat(published_str.replace("Z", "+00:00"))
                    if pub_dt < cutoff - timedelta(days=3):
                        continue
                except Exception:
                    pass

                authors = [
                    _clean_ws(a.findtext("atom:name", default="", namespaces=ATOM_NS) or "")
                    for a in entry.findall("atom:author", ATOM_NS)
                ]
                authors = [a for a in authors if a]
                categories = [
                    c.attrib.get("term", "")
                    for c in entry.findall("atom:category", ATOM_NS)
                    if c.attrib.get("term")
                ]

                extracted_urls = extract_urls_from_text(f"{summary} {comment}")
                full_summary = f"{summary} [Comment: {comment}]" if comment else summary

                items.append(
                    RawItem(
                        source_type="arxiv",
                        source_item_id=arxiv_id,
                        url=f"https://arxiv.org/abs/{arxiv_id}",
                        canonical_url=f"https://arxiv.org/abs/{arxiv_id}",
                        title=title,
                        summary_raw=full_summary,
                        author=", ".join(authors[:5]),
                        author_handle=authors[0] if authors else "",
                        published_at=published_str,
                        metrics={
                            "categories": categories[:5],
                            "has_code_link": any("github.com" in u.lower() for u in extracted_urls),
                        },
                        extracted_urls=extracted_urls,
                        extra={"arxiv_id": arxiv_id, "categories": categories},
                    )
                )
        except Exception as exc:
            logger.warning("arXiv fetch failed: %s", exc)
        return items

    async def fetch(self) -> list[RawItem]:
        async with build_async_client(self.settings, timeout=20.0) as client:
            hf_papers_res, hf_spaces_res, arxiv_res = await asyncio.gather(
                self._fetch_hf_daily_papers(client),
                self._fetch_hf_spaces(client),
                self._fetch_arxiv_papers(client),
                return_exceptions=True,
            )

        items: list[RawItem] = []
        for res in (hf_papers_res, hf_spaces_res, arxiv_res):
            if isinstance(res, list):
                items.extend(res)

        logger.info("ArxivHFAdapter fetched %d total items", len(items))
        return items
