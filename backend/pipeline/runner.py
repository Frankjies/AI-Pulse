"""Daily Pipeline Runner: Process Lock, Live Progress Tracker, MMR Diversity Rerank & Persistence."""

from __future__ import annotations

import asyncio
import logging
import os
import re
import sys
import threading
import time
import uuid
from collections import Counter
from typing import Any

from bs4 import BeautifulSoup

import backend.config as _cfg
from backend.config import LOCK_FILE_PATH, ensure_runtime_dirs, load_settings, redact_secrets
from backend.ingest.arxiv_hf_adapter import ArxivHFAdapter
from backend.ingest.base import BaseAdapter, RawItem, build_async_client, download_thumbnail, is_safe_public_url
from backend.ingest.community_adapter import CommunityAdapter
from backend.ingest.github_adapter import (
    GitHubAdapter,
    cache_github_html,
    lookup_github_html,
)
from backend.ingest.x_adapter import XSocialAdapter
from backend.pipeline.canonicalizer import CanonicalEntity, canonicalize_items, expand_short_urls
from backend.pipeline.scorer_stage1 import run_stage1_funnel
from backend.pipeline.scorer_stage2 import ensure_chinese_translations, run_stage2_scoring
from backend.storage.repository import Repository, local_now_iso, today_date_str

logger = logging.getLogger("ai_pulse.pipeline.runner")

STALE_LOCK_SECONDS = 900  # 15 minutes
_PID_RE = re.compile(r"\bpid=(\d+)\b")


class ProcessFileLock:
    """Cross-process exclusive lock using atomic O_CREAT|O_EXCL file creation with dead-PID recovery."""

    def __init__(self, lock_path=LOCK_FILE_PATH) -> None:
        self.lock_path = lock_path
        self._acquired = False

    @staticmethod
    def _is_pid_alive(pid: int) -> bool:
        """Return True if a process with the given PID is currently running."""
        if pid <= 0:
            return False
        if sys.platform == "win32":
            try:
                import ctypes

                PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
                STILL_ACTIVE = 259
                ERROR_ACCESS_DENIED = 5
                kernel32 = ctypes.windll.kernel32
                handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
                if not handle:
                    return kernel32.GetLastError() == ERROR_ACCESS_DENIED
                try:
                    exit_code = ctypes.c_ulong(0)
                    if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                        return exit_code.value == STILL_ACTIVE
                    return False
                finally:
                    kernel32.CloseHandle(handle)
            except Exception:
                return False
        else:
            try:
                os.kill(int(pid), 0)
                return True
            except ProcessLookupError:
                return False
            except PermissionError:
                return True
            except OSError:
                return False

    def _is_lock_stale(self) -> bool:
        try:
            age = time.time() - self.lock_path.stat().st_mtime
            if age > STALE_LOCK_SECONDS:
                return True
            content = self.lock_path.read_text(encoding="utf-8", errors="ignore")
            m = _PID_RE.search(content)
            if not m:
                return True
            owner_pid = int(m.group(1))
            return not self._is_pid_alive(owner_pid)
        except FileNotFoundError:
            return False
        except Exception:
            return True

    def acquire(self) -> bool:
        ensure_runtime_dirs()
        # Clean up stale lock if older than 15 minutes or owning PID is dead
        if self.lock_path.exists() and self._is_lock_stale():
            try:
                self.lock_path.unlink(missing_ok=True)
            except Exception:
                pass
        try:
            fd = os.open(str(self.lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(f"pid={os.getpid()} started={local_now_iso()}\n")
            self._acquired = True
            return True
        except FileExistsError:
            return False
        except Exception as exc:
            logger.warning("Failed to create lock file: %s", exc)
            return False

    def release(self) -> None:
        if self._acquired:
            try:
                self.lock_path.unlink(missing_ok=True)
            except Exception:
                pass
            self._acquired = False


class SyncProgressTracker:
    """Thread-safe in-memory sync status exposed via GET /api/sync/status."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._state: dict[str, Any] = {
            "running": False,
            "run_id": "",
            "stage": "idle",
            "stage_label": "待命",
            "progress": 0,
            "stages": self._default_stages(),
            "last_completed_at": None,
            "error": None,
            "warning": None,
        }

    @staticmethod
    def _default_stages(llm_label: str = "Gemini 2.5 Flash", output_language: str = "zh") -> list[dict[str, Any]]:
        if (output_language or "zh").strip().lower() == "en":
            return [
                {"key": "github", "name": "GitHub Breakouts & Trending", "status": "pending", "count": 0, "duration_ms": 0, "error": None},
                {"key": "hf_arxiv", "name": "arXiv + HF Daily Papers & Spaces", "status": "pending", "count": 0, "duration_ms": 0, "error": None},
                {"key": "community", "name": "Hacker News + Tier-1 Lab RSS", "status": "pending", "count": 0, "duration_ms": 0, "error": None},
                {"key": "x", "name": "X / Bluesky Signal Stream", "status": "pending", "count": 0, "duration_ms": 0, "error": None},
                {"key": "fuse_score", "name": f"Cross-Source Merge & {llm_label} Synthesis", "status": "pending", "count": 0, "duration_ms": 0, "error": None},
            ]
        return [
            {"key": "github", "name": "GitHub 飙升与 Trending", "status": "pending", "count": 0, "duration_ms": 0, "error": None},
            {"key": "hf_arxiv", "name": "arXiv + HF Daily Papers & Spaces", "status": "pending", "count": 0, "duration_ms": 0, "error": None},
            {"key": "community", "name": "Hacker News + 顶级 Lab RSS", "status": "pending", "count": 0, "duration_ms": 0, "error": None},
            {"key": "x", "name": "X / Bluesky 信号流", "status": "pending", "count": 0, "duration_ms": 0, "error": None},
            {"key": "fuse_score", "name": f"跨源归并与 {llm_label} 精评", "status": "pending", "count": 0, "duration_ms": 0, "error": None},
        ]

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                **self._state,
                "stages": [dict(s) for s in self._state["stages"]],
            }

    def is_running(self) -> bool:
        with self._lock:
            return bool(self._state["running"])

    def start(self, run_id: str, llm_label: str, output_language: str = "zh") -> None:
        is_en = (output_language or "zh").strip().lower() == "en"
        with self._lock:
            self._state["running"] = True
            self._state["run_id"] = run_id
            self._state["stage"] = "ingesting"
            self._state["stage_label"] = (
                "Fetching live AI signals across sources..."
                if is_en
                else "正在并发采集多源 AI 信号..."
            )
            self._state["progress"] = 8
            self._state["stages"] = self._default_stages(llm_label, output_language=output_language)
            self._state["error"] = None
            self._state["warning"] = None

    def update_stage(
        self,
        key: str,
        status: str,
        *,
        count: int | None = None,
        duration_ms: int | None = None,
        error: str | None = None,
        stage: str | None = None,
        stage_label: str | None = None,
        progress: int | None = None,
    ) -> None:
        with self._lock:
            for s in self._state["stages"]:
                if s["key"] == key:
                    s["status"] = status
                    if count is not None:
                        s["count"] = int(count)
                    if duration_ms is not None:
                        s["duration_ms"] = int(duration_ms)
                    s["error"] = error
                    break
            if stage is not None:
                self._state["stage"] = stage
            if stage_label is not None:
                self._state["stage_label"] = stage_label
            if progress is not None:
                self._state["progress"] = max(0, min(100, int(progress)))

    def finish(
        self,
        error: str | None = None,
        output_language: str = "zh",
        warning: str | None = None,
    ) -> None:
        is_en = (output_language or "zh").strip().lower() == "en"
        clean_warning = (warning or "").strip() or None
        with self._lock:
            self._state["running"] = False
            self._state["warning"] = clean_warning
            if error:
                self._state["stage"] = "error"
                self._state["stage_label"] = "Sync failed" if is_en else "同步失败"
                self._state["error"] = error
            else:
                self._state["stage"] = "done"
                self._state["stage_label"] = "Sync complete" if is_en else "同步完成"
                self._state["progress"] = 100
                self._state["last_completed_at"] = local_now_iso()
                self._state["error"] = None


sync_tracker = SyncProgressTracker()


def _mmr_select_dual_track(
    candidates: list[CanonicalEntity],
    daily_limit: int = 16,
    track_a_ratio: int = 50,
    max_per_tag: int = 3,
    max_per_org: int = 3,
) -> list[CanonicalEntity]:
    """
    Select final Top N respecting dual-track quota (track_a_ratio) and MMR diversity caps
    (at most 3 items sharing the same primary tag or lab/author).
    """
    valid = [c for c in candidates if c.slop_penalty < 25.0]
    if not valid:
        valid = list(candidates)

    valid.sort(key=lambda c: (c.score_final, c.resonance_count, c.score_velocity), reverse=True)

    quota_a = round(daily_limit * (max(0, min(100, track_a_ratio)) / 100.0))
    quota_b = max(0, daily_limit - quota_a)

    hybrids = [c for c in valid if c.track == "hybrid"]
    algos = [c for c in valid if c.track == "algorithmic"]
    creatives = [c for c in valid if c.track == "creative"]

    selected: list[CanonicalEntity] = []
    selected_ids: set[str] = set()
    tag_counts: Counter[str] = Counter()
    org_counts: Counter[str] = Counter()
    source_counts: Counter[str] = Counter()

    # Per-source diversity caps so no single platform (like HF Spaces) monopolizes the digest
    scale = max(1.0, daily_limit / 16.0)
    source_caps: dict[str, int] = {
        "hf_space": max(2, round(2 * scale)),
        "rss": max(3, round(3 * scale)),
        "x": max(4, round(4 * scale)),
        "hn": max(4, round(4 * scale)),
        "arxiv": max(5, round(5 * scale)),
        "hf_paper": max(5, round(5 * scale)),
        "github": max(6, round(6 * scale)),
    }

    def _primary_src(ent: CanonicalEntity) -> str:
        return ent.source_types[0] if ent.source_types else "other"

    def _can_pick(ent: CanonicalEntity, strict: bool = True) -> bool:
        if ent.canonical_id in selected_ids:
            return False
        psrc = _primary_src(ent)
        # Always enforce strict cap on hf_space even in backfill pass
        if psrc == "hf_space" and source_counts[psrc] >= source_caps["hf_space"]:
            return False
        if not strict:
            return True
        if psrc in source_caps and source_counts[psrc] >= source_caps[psrc]:
            return False
        primary_tag = ent.sub_tags[0] if ent.sub_tags else ""
        if primary_tag and tag_counts[primary_tag] >= max_per_tag:
            return False
        author = (ent.raw_items[0].author or "").strip().lower() if ent.raw_items else ""
        if author and len(author) >= 3 and org_counts[author] >= max_per_org:
            return False
        return True

    def _pick(ent: CanonicalEntity) -> None:
        selected.append(ent)
        selected_ids.add(ent.canonical_id)
        source_counts[_primary_src(ent)] += 1
        if ent.sub_tags:
            tag_counts[ent.sub_tags[0]] += 1
        if ent.raw_items and ent.raw_items[0].author:
            org_counts[ent.raw_items[0].author.strip().lower()] += 1

    # 1. Lead with top hybrid breakthroughs (counts half toward both tracks, capped at ~25% of daily_limit)
    hybrid_cap = max(2, daily_limit // 4)
    picked_hybrids = 0
    for ent in hybrids:
        if picked_hybrids >= hybrid_cap or len(selected) >= daily_limit:
            break
        if _can_pick(ent, strict=True):
            _pick(ent)
            picked_hybrids += 1

    # Distribute remaining quota cleanly across Track A and Track B
    rem_a = max(0, quota_a - picked_hybrids // 2)
    rem_b = max(0, daily_limit - len(selected) - rem_a)

    def _fill_from(pool: list[CanonicalEntity], target: int) -> None:
        picked = 0
        for strict in (True, False):
            for ent in pool:
                if picked >= target or len(selected) >= daily_limit:
                    return
                if _can_pick(ent, strict=strict):
                    _pick(ent)
                    picked += 1

    _fill_from(algos, rem_a)
    _fill_from(creatives, rem_b)

    # Backfill if either track had fewer candidates than its quota
    if len(selected) < daily_limit:
        for strict in (True, False):
            for ent in valid:
                if len(selected) >= daily_limit:
                    break
                if _can_pick(ent, strict=strict):
                    _pick(ent)

    selected.sort(key=lambda c: (c.score_final, c.resonance_count), reverse=True)
    return selected


def _extract_github_image_candidates(html_text: str, slug: str) -> list[tuple[str, str]]:
    """Parse custom social preview & clean README images from a GitHub repository HTML page."""
    bad_img_words = (
        "shields.io", "badge", "travis-ci", "codecov", "coveralls",
        "star-history", "contrib.rocks", "avatars.githubusercontent",
        "opengraph.githubassets.com", "github.githubassets.com",
        "discord", "buymeacoffee", "ko-fi", "patreon", "sponsor",
    )
    candidates: list[tuple[str, str]] = []
    soup = BeautifulSoup(html_text, "html.parser")
    # (a) Custom uploaded social preview (NOT auto-generated opengraph.githubassets.com)
    og = soup.find("meta", property="og:image")
    if og and og.get("content"):
        og_u = str(og["content"]).strip()
        if "repository-images.githubusercontent.com" in og_u and is_safe_public_url(og_u):
            candidates.append((og_u, slug))
    # (b) Real README images/screenshots/diagrams
    article = soup.find("article", class_=re.compile("markdown-body"))
    if article:
        for img in article.find_all("img", limit=18):
            src = str(img.get("data-canonical-src") or img.get("src") or "").strip()
            if not src:
                continue
            if src.startswith("/"):
                src = f"https://github.com{src}"
            low_src = src.lower()
            if not low_src.startswith("http") or low_src.endswith(".svg"):
                continue
            if any(bw in low_src for bw in bad_img_words):
                continue
            if not is_safe_public_url(src):
                continue
            # Skip tiny icons via explicit width/height attributes
            w_attr = str(img.get("width") or "").replace("px", "").strip()
            if w_attr.isdigit() and int(w_attr) < 140:
                continue
            candidates.append((src, slug))
            if len(candidates) >= 4:
                break
    return candidates


async def hydrate_selected_thumbnails(
    selected: list[CanonicalEntity],
    settings: AppSettings,
    html_cache: dict[str, str] | None = None,
) -> int:
    """
    Post-selection real thumbnail hydrator for the final Top N winning items:
      1. GitHub repo -> custom social preview / clean README screenshot (checks per-run html_cache first!)
      2. HF Space -> Hugging Face official Space social thumbnail
      3. Web / Blog / Demo -> page <meta property="og:image">
    Runs concurrently on only the ~16 winning items (~2s total).
    """
    targets = [e for e in selected if not e.media_thumb_path]
    if not targets:
        return 0

    sem = asyncio.Semaphore(6)
    hydrated = 0
    cache_hits = 0

    async with build_async_client(settings, timeout=8.0) as client:

        async def _hydrate_one(ent: CanonicalEntity) -> None:
            nonlocal hydrated, cache_hits
            async with sem:
                links = ent.links or {}
                candidates: list[tuple[str, str]] = []  # (image_url, slug)

                # 1. GitHub repo -> ONLY real custom social cover (repository-images.githubusercontent.com)
                #    or real README screenshot/demo images (skip generic white opengraph.githubassets.com text cards!)
                gh_url = links.get("github", "")
                m_gh = re.search(r"github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)", gh_url)
                if m_gh:
                    owner, repo_name = m_gh.group(1), m_gh.group(2).removesuffix(".git")
                    slug = f"gh_{owner}_{repo_name}"
                    repo_key = f"{owner}/{repo_name}"
                    page_url = f"https://github.com/{repo_key}"
                    try:
                        html_text = lookup_github_html(html_cache, repo_key=repo_key, url=page_url)
                        if html_text is not None:
                            cache_hits += 1
                        else:
                            r = await client.get(page_url, timeout=6.0)
                            if r.status_code == 200:
                                html_text = r.text
                                cache_github_html(
                                    html_cache,
                                    repo_key=repo_key,
                                    url=page_url,
                                    html=html_text,
                                )
                        if html_text:
                            candidates.extend(_extract_github_image_candidates(html_text, slug))
                    except Exception:
                        pass

                # 2. Hugging Face Space visual thumbnail (skip white PDF text-page paper crops!)
                demo_url = links.get("demo", "")
                m_sp = re.search(r"huggingface\.co/spaces/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)", demo_url)
                if m_sp:
                    sp_owner, sp_name = m_sp.group(1), m_sp.group(2)
                    candidates.append(
                        (
                            f"https://cdn-thumbnails.huggingface.co/social-thumbnails/spaces/{sp_owner}/{sp_name}.png",
                            f"hf_space_{sp_owner}_{sp_name}",
                        )
                    )

                # 3. Generic web/blog/project-page og:image (great for .github.io paper project pages!)
                web_url = links.get("web") or links.get("demo") or ""
                if (
                    web_url
                    and not candidates
                    and "huggingface.co/papers/" not in web_url
                    and "arxiv.org/" not in web_url
                    and is_safe_public_url(web_url)
                ):
                    try:
                        async with client.stream("GET", web_url, timeout=5.0, follow_redirects=True) as r:
                            if (
                                r.status_code == 200
                                and is_safe_public_url(str(r.url))
                                and "text/html" in (r.headers.get("content-type") or "").lower()
                            ):
                                html_buf = bytearray()
                                async for chunk in r.aiter_bytes(chunk_size=16384):
                                    html_buf.extend(chunk)
                                    if len(html_buf) >= 65536:
                                        break
                                html_snippet = html_buf[:65536].decode("utf-8", errors="ignore")
                                soup = BeautifulSoup(html_snippet, "html.parser")
                                og = soup.find("meta", property="og:image") or soup.find(
                                    "meta", attrs={"name": "twitter:image"}
                                )
                                if og and og.get("content"):
                                    img_u = str(og["content"]).strip()
                                    if (
                                        img_u.startswith("http")
                                        and "opengraph.githubassets.com" not in img_u
                                        and is_safe_public_url(img_u)
                                    ):
                                        candidates.append((img_u, f"web_{ent.canonical_id[:12]}"))
                    except Exception:
                        pass

                for img_url, slug in candidates:
                    if not is_safe_public_url(img_url):
                        continue
                    fname = await download_thumbnail(client, img_url, slug=slug, timeout=6.0)
                    if fname:
                        # Reject tiny images (< 12KB) or icon-sized badges and unlink rejected files
                        fpath = _cfg.THUMBS_DIR / fname
                        if fpath.exists():
                            if fpath.stat().st_size >= 12000:
                                ent.media_thumb_path = fname
                                hydrated += 1
                                return
                            try:
                                fpath.unlink(missing_ok=True)
                            except Exception:
                                pass

        await asyncio.gather(*(_hydrate_one(e) for e in targets), return_exceptions=True)

    logger.info(
        "Post-selection thumbnail hydration: %d/%d winners hydrated (github_html_cache hits=%d)",
        hydrated,
        len(targets),
        cache_hits,
    )
    return hydrated


def _entity_to_storage_dict(ent: CanonicalEntity, is_selected: bool) -> dict[str, Any]:
    return {
        "canonical_id": ent.canonical_id,
        "primary_title": ent.primary_title,
        "title_zh": ent.title_zh or ent.primary_title,
        "subtitle": ent.subtitle,
        "one_liner": ent.one_liner or ent.primary_title,
        "why_it_matters": ent.why_it_matters,
        "mechanism_note": ent.mechanism_note,
        "track": ent.track,
        "sub_tags": ent.sub_tags,
        "repro_difficulty": ent.repro_difficulty,
        "repro_note": ent.repro_note,
        "read_time_min": ent.read_time_min,
        "links": ent.links,
        "source_types": ent.source_types,
        "resonance_count": ent.resonance_count,
        "resonance_timeline": ent.resonance_timeline,
        "stars": ent.stars,
        "star_delta_24h": ent.star_delta_24h,
        "sparkline": ent.sparkline,
        "art_seed": ent.art_seed,
        "score_velocity": ent.score_velocity,
        "score_pedigree": ent.score_pedigree,
        "score_resonance": ent.score_resonance,
        "score_novelty": ent.score_novelty,
        "score_llm_algo": ent.score_llm_algo,
        "score_llm_creative": ent.score_llm_creative,
        "slop_penalty": ent.slop_penalty,
        "score_stage1": ent.score_stage1,
        "score_final": ent.score_final,
        "is_selected": is_selected,
        "llm_model_used": ent.llm_model_used,
        "media_thumb_path": ent.media_thumb_path,
        "merge_audit": ent.merge_audit,
    }


async def run_daily_pipeline(
    *,
    force: bool = True,
    repo: Repository | None = None,
    notify: bool = False,
) -> dict[str, Any]:
    """Execute the end-to-end daily ingestion, canonicalization, scoring, and persistence pipeline."""
    repo = repo or Repository()
    settings = load_settings()
    digest_date = today_date_str()
    run_id = f"run_{datetime_tag()}_{uuid.uuid4().hex[:6]}"

    file_lock = ProcessFileLock()
    if sync_tracker.is_running() or not file_lock.acquire():
        return {
            "started": False,
            "already_running": True,
            "run_id": sync_tracker.snapshot().get("run_id") or run_id,
        }

    output_lang = getattr(settings, "output_language", "zh") or "zh"
    is_en = output_lang == "en"

    if settings.is_llm_configured():
        llm_label = (
            settings.gemini_model
            if (settings.llm_provider or "gemini").strip().lower() == "gemini"
            else (settings.openai_model or "OpenAI-Compat")
        )
    else:
        llm_label = "Local Heuristic Evaluator" if is_en else "本地智能精评"
    sync_tracker.start(run_id, llm_label, output_language=output_lang)
    github_html_cache: dict[str, str] = {}

    try:
        # Step 1: Parallel fault-isolated ingestion adapters
        gh_adapter = GitHubAdapter(settings, repo=repo)
        if hasattr(gh_adapter, "html_cache"):
            gh_adapter.html_cache = github_html_cache
        adapters: list[BaseAdapter] = [
            gh_adapter,
            ArxivHFAdapter(settings),
            CommunityAdapter(settings),
            XSocialAdapter(settings),
        ]

        async def _run_adapter(adapter: BaseAdapter) -> tuple[str, list[RawItem]]:
            sync_tracker.update_stage(adapter.adapter_key, "running")
            t0 = time.perf_counter()
            try:
                items = await adapter.fetch()
                dur_ms = int((time.perf_counter() - t0) * 1000)
                status = "ok" if items else "degraded"
                err = (
                    None
                    if items
                    else (
                        "No items fetched (network limited or no recent updates)"
                        if is_en
                        else "未抓取到条目（可能网络受限或数据源暂无更新）"
                    )
                )
                repo.record_source_run(
                    run_id=run_id,
                    stage=adapter.adapter_key,
                    status=status,
                    items_count=len(items),
                    duration_ms=dur_ms,
                    error_message=err,
                )
                sync_tracker.update_stage(
                    adapter.adapter_key,
                    status,
                    count=len(items),
                    duration_ms=dur_ms,
                    error=err,
                )
                return adapter.adapter_key, items
            except Exception as exc:
                dur_ms = int((time.perf_counter() - t0) * 1000)
                err_msg = redact_secrets(str(exc))[:300]
                logger.error("Adapter %s failed: %s", adapter.adapter_key, err_msg)
                repo.record_source_run(
                    run_id=run_id,
                    stage=adapter.adapter_key,
                    status="failed",
                    items_count=0,
                    duration_ms=dur_ms,
                    error_message=err_msg,
                )
                sync_tracker.update_stage(
                    adapter.adapter_key,
                    "failed",
                    count=0,
                    duration_ms=dur_ms,
                    error=err_msg,
                )
                return adapter.adapter_key, []

        adapter_results = await asyncio.gather(*(_run_adapter(a) for a in adapters))
        all_raw: list[RawItem] = []
        for _, batch_items in adapter_results:
            all_raw.extend(batch_items)

        sync_tracker.update_stage(
            "fuse_score",
            "running",
            stage="fusing",
            stage_label=(
                f"Merging {len(all_raw)} raw signals and running dual-track scoring..."
                if is_en
                else f"正在归并 {len(all_raw)} 条原始信号并执行双轨评分..."
            ),
            progress=55,
        )

        t_fuse = time.perf_counter()

        # Persist raw_items first
        if all_raw:
            await expand_short_urls(all_raw, settings=settings)

        # Step 2: Bounded Union-Find Canonicalization (threshold=4 preserves 4-platform viral stories)
        entities = canonicalize_items(all_raw, hub_threshold=4)

        # Persist raw_items with canonical_id links
        if all_raw:
            repo.upsert_raw_items([it.to_db_dict() for it in all_raw])
            link_pairs: list[tuple[str, str, str]] = []
            for ent in entities:
                for raw in ent.raw_items:
                    link_pairs.append((ent.canonical_id, raw.source_type, raw.source_item_id))
            repo.link_raw_items_to_canonical(link_pairs)

        # Avoid re-selecting items already pushed in prior days (unless force & pool is small)
        recent_selected = repo.get_recent_selected_keys(days=6, exclude_date=digest_date)
        fresh_entities = [e for e in entities if e.canonical_id not in recent_selected]
        if len(fresh_entities) < settings.daily_limit:
            fresh_entities = entities

        # Step 3: Stage 1 Zero-Cost Wide-Net Funnel (up to 120 candidates when LLM active)
        llm_active = settings.is_llm_configured()
        pool_target = int(settings.llm_candidate_pool) if llm_active else 60
        half_pool = max(15, pool_target // 2)
        n_wild = max(4, round(half_pool * 0.2))
        n_reg = max(10, half_pool - n_wild)
        candidates = run_stage1_funnel(
            fresh_entities,
            track_a_regular=n_reg,
            track_a_wildcards=n_wild,
            track_b_regular=n_reg,
            track_b_wildcards=n_wild,
            user_focus_topics=settings.user_focus_topics,
        )

        sync_tracker.update_stage(
            "fuse_score",
            "running",
            stage="scoring",
            stage_label=(
                f"Evaluating {len(candidates)} high-potential candidates with {llm_label}..."
                if is_en
                else f"正在使用 {llm_label} 精评 {len(candidates)} 条高潜候选..."
            ),
            progress=72,
        )

        # Step 4: Stage 2 Structured LLM Evaluator (Gemini 2.5 Flash / OpenAI / Local Fallback)
        def _on_stage2_progress(pct: int, label: str) -> None:
            sync_tracker.update_stage(
                "fuse_score",
                "running",
                stage="scoring",
                stage_label=label,
                progress=pct,
            )

        s2_metrics = await run_stage2_scoring(
            candidates,
            settings=settings,
            batch_size=5,
            on_progress=_on_stage2_progress,
        )

        # Step 5: MMR Diversity Rerank & Dual-Track Quota Selection
        selected = _mmr_select_dual_track(
            candidates,
            daily_limit=int(settings.daily_limit),
            track_a_ratio=int(settings.track_a_ratio),
        )
        selected_ids = {e.canonical_id for e in selected}

        # Step 5.5: Guarantee crisp Chinese titles & summaries ONLY when output_language == "zh"
        if output_lang == "zh":
            sync_tracker.update_stage(
                "fuse_score",
                "running",
                stage="translating",
                stage_label=f"正在润色 {len(selected)} 条精选项目中文标题与简介...",
                progress=90,
            )
            await ensure_chinese_translations(selected, settings=settings)

        # Step 5.6: Hydrate real cover thumbnails for all final winning items (~2s)
        sync_tracker.update_stage(
            "fuse_score",
            "running",
            stage="thumbnails",
            stage_label=(
                f"Hydrating cover thumbnails for {len(selected)} curated items..."
                if is_en
                else f"正在为 {len(selected)} 条精选项目抓取高清封面图..."
            ),
            progress=94,
        )
        await hydrate_selected_thumbnails(selected, settings=settings, html_cache=github_html_cache)

        # Persist all Stage-2 evaluated candidates (marking selected Top N with is_selected=1)
        storage_rows = [
            _entity_to_storage_dict(ent, is_selected=(ent.canonical_id in selected_ids))
            for ent in candidates
        ]
        # Also store basic non-selected fresh canonical entities for stats accuracy,
        # NEVER passing non-evaluated historical items (already selected on earlier dates)
        # with empty LLM fields & score_final=0 into save_canonical_items!
        cand_ids = {c.canonical_id for c in candidates}
        for ent in fresh_entities:
            if ent.canonical_id not in cand_ids and ent.canonical_id not in recent_selected:
                storage_rows.append(_entity_to_storage_dict(ent, is_selected=False))

        if storage_rows:
            repo.save_canonical_items(digest_date, storage_rows, reset_selection_for_date=True)

        fuse_ms = int((time.perf_counter() - t_fuse) * 1000)
        fuse_warning = (s2_metrics.warning_message or "").strip() or None
        repo.record_source_run(
            run_id=run_id,
            stage="fuse_score",
            status="ok" if selected else "degraded",
            items_count=len(selected),
            duration_ms=fuse_ms,
            prompt_tokens=s2_metrics.prompt_tokens,
            completion_tokens=s2_metrics.completion_tokens,
            est_cost_cny=s2_metrics.est_cost_cny,
            error_message=(
                fuse_warning
                if selected
                else (
                    "No curated items produced; check network or proxy settings"
                    if is_en
                    else "未产出精选条目，请检查网络或代理设置"
                )
            ),
        )
        sync_tracker.update_stage(
            "fuse_score",
            "ok" if selected else "degraded",
            count=len(selected),
            duration_ms=fuse_ms,
            error=fuse_warning,
            progress=100,
        )
        sync_tracker.finish(output_language=output_lang, warning=fuse_warning)

        # Non-fatal Monday weekly auto-refresh (or first-time bootstrap when weekly_digests has 0 rows)
        if selected:
            try:
                from backend.pipeline.weekly import maybe_auto_refresh_monday_weekly

                await maybe_auto_refresh_monday_weekly(
                    repo=repo,
                    settings=settings,
                    allow_bootstrap=True,
                )
            except Exception as weekly_exc:
                logger.warning("Weekly digest auto-refresh skipped: %s", redact_secrets(weekly_exc))

        if notify and selected:
            try:
                from backend.desktop.notifier import notify_digest_ready

                notify_digest_ready(len(selected), digest_date)
            except Exception:
                pass

        # Non-fatal orphan thumbnail disk hygiene (>30 days unreferenced files)
        try:
            removed_thumbs = repo.cleanup_orphan_thumbnails(max_age_days=30)
            if removed_thumbs > 0:
                logger.info("Cleaned up %d orphan thumbnail(s) older than 30 days", removed_thumbs)
        except Exception as thumb_exc:
            logger.warning("Orphan thumbnail cleanup skipped: %s", redact_secrets(thumb_exc))

        return {
            "started": True,
            "already_running": False,
            "run_id": run_id,
            "digest_date": digest_date,
            "raw_count": len(all_raw),
            "canonical_count": len(entities),
            "selected_count": len(selected),
            "llm_model_used": s2_metrics.model_used,
            "est_cost_cny": s2_metrics.est_cost_cny,
            "warning": fuse_warning or "",
        }
    except Exception as exc:
        safe_err = redact_secrets(str(exc))[:300]
        logger.error("Daily pipeline crashed: %s", safe_err)
        sync_tracker.finish(error=safe_err, output_language=output_lang)
        repo.record_source_run(
            run_id=run_id,
            stage="fuse_score",
            status="failed",
            items_count=0,
            duration_ms=0,
            error_message=safe_err,
        )
        raise
    finally:
        github_html_cache.clear()
        file_lock.release()


def datetime_tag() -> str:
    from datetime import datetime

    return datetime.now().strftime("%Y%m%d_%H%M%S")
