"""Repository methods for AI Pulse storage, digest queries, FTS5 search, snapshots, and split mis-merge."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import backend.config as _cfg
from backend.config import load_settings, sanitize_http_url, sanitize_links_dict
from backend.storage.db import Database, get_db

ALLOWED_SOURCES = {"github", "arxiv", "hf_paper", "hf_space", "hn", "rss", "x"}

ALLOWED_ART_SEEDS = {
    "3dgs",
    "game",
    "blender",
    "shader",
    "voxel",
    "sparse",
    "world",
    "mcts",
    "kernel",
    "agent",
    "render",
    "graph",
}


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def local_now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def today_date_str() -> str:
    return datetime.now().astimezone().strftime("%Y-%m-%d")


def _safe_json_loads(raw: str | None, default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except Exception:
        return default


def _sanitize_fts_query(q: str) -> str:
    """Convert user search string into a safe FTS5 MATCH expression."""
    cleaned = (q or "").replace("\x00", "").strip()
    tokens = re.findall(r"[\w\u4e00-\u9fff]+", cleaned)
    if not tokens:
        return ""
    return " AND ".join(f'"{tok}"*' for tok in tokens[:8])


def _escape_like(term: str) -> str:
    """Escape SQL LIKE wildcard characters (%, _, \\) for safe ESCAPE '\\' matching."""
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _has_cjk(text: str) -> bool:
    return bool(re.search(r"[\u4e00-\u9fff]", text or ""))


def _md_escape_url(url: str) -> str:
    """Neutralize Markdown link injection characters inside (...)."""
    return (
        url.replace(" ", "%20")
        .replace("(", "%28")
        .replace(")", "%29")
        .replace("[", "%5B")
        .replace("]", "%5D")
    )


def _thumb_path_to_url(media_thumb_path: str | None) -> str | None:
    if not media_thumb_path:
        return None
    val = str(media_thumb_path).strip()
    if not val:
        return None
    if val.startswith("/media/thumbs/") or val.startswith("http://") or val.startswith("https://"):
        return val
    filename = Path(val).name
    if not filename:
        return None
    return f"/media/thumbs/{filename}"


def _format_item_row(row: sqlite3.Row) -> dict[str, Any]:
    """Convert a joined canonical_items + user_actions row to the exact API_CONTRACT item shape."""
    why_list = _safe_json_loads(row["why_it_matters_json"], [])
    if not isinstance(why_list, list):
        why_list = []

    sub_tags = _safe_json_loads(row["sub_tags_json"], [])
    if not isinstance(sub_tags, list):
        sub_tags = []

    links = sanitize_links_dict(_safe_json_loads(row["links_json"], {}))

    source_types = _safe_json_loads(row["source_types_json"], [])
    if not isinstance(source_types, list):
        source_types = []

    timeline = _safe_json_loads(row["resonance_timeline_json"], [])
    if not isinstance(timeline, list):
        timeline = []

    sparkline = _safe_json_loads(row["sparkline_json"], [])
    if not isinstance(sparkline, list):
        sparkline = []

    merge_audit = _safe_json_loads(row["merge_audit_json"], {})
    merged_raw_count = 0
    if isinstance(merge_audit, dict):
        raw_ids = merge_audit.get("raw_source_ids") or merge_audit.get("members") or []
        merged_raw_count = len(raw_ids) if isinstance(raw_ids, list) else 0

    resonance_count = int(row["resonance_count"] or len(source_types) or 1)
    can_split = resonance_count > 1 or merged_raw_count > 1

    art_seed = (row["art_seed"] or "agent").strip().lower()
    if art_seed not in ALLOWED_ART_SEEDS:
        art_seed = "agent"

    score_algo = float(row["score_llm_algo"] or 0.0)
    score_creative = float(row["score_llm_creative"] or 0.0)
    score_novelty = float(row["score_novelty"] or max(score_algo, score_creative))

    return {
        "canonical_id": row["canonical_id"],
        "digest_date": row["digest_date"],
        "primary_title": row["primary_title"],
        "title_zh": row["title_zh"] or row["primary_title"],
        "subtitle": row["subtitle"] or "",
        "one_liner": row["one_liner"] or "",
        "why_it_matters": why_list,
        "mechanism_note": row["mechanism_note"] or "",
        "track": row["track"] or "creative",
        "sub_tags": sub_tags,
        "repro_difficulty": int(row["repro_difficulty"] or 3),
        "repro_note": row["repro_note"] or "",
        "read_time_min": int(row["read_time_min"] or 3),
        "links": links,
        "source_types": source_types,
        "resonance_count": resonance_count,
        "resonance_timeline": timeline,
        "stars": int(row["stars"] or 0),
        "star_delta_24h": int(row["star_delta_24h"] or 0),
        "sparkline": [int(x) for x in sparkline if isinstance(x, (int, float))],
        "media_thumb_url": _thumb_path_to_url(row["media_thumb_path"]),
        "art_seed": art_seed,
        "scores": {
            "final": round(float(row["score_final"] or 0.0), 1),
            "velocity": round(float(row["score_velocity"] or 0.0), 1),
            "pedigree": round(float(row["score_pedigree"] or 0.0), 1),
            "resonance": round(float(row["score_resonance"] or 0.0), 1),
            "novelty": round(score_novelty, 1),
            "llm_algo": round(score_algo, 1),
            "llm_creative": round(score_creative, 1),
            "slop_penalty": round(float(row["slop_penalty"] or 0.0), 1),
        },
        "llm_model_used": row["llm_model_used"] or "local-heuristic-fallback",
        "can_split": can_split,
        "user_action": {
            "is_read": bool(row["ua_is_read"] or 0),
            "is_bookmarked": bool(row["ua_is_bookmarked"] or 0),
            "repro_status": row["ua_repro_status"] or "none",
            "feedback": int(row["ua_feedback"] or 0),
            "user_note": row["ua_user_note"] or "",
        },
    }


_ITEM_SELECT_SQL = """
SELECT
    c.*,
    ua.is_read AS ua_is_read,
    ua.is_bookmarked AS ua_is_bookmarked,
    ua.repro_status AS ua_repro_status,
    ua.feedback AS ua_feedback,
    ua.user_note AS ua_user_note
FROM canonical_items c
LEFT JOIN user_actions ua ON c.canonical_id = ua.canonical_id
"""


class Repository:
    """High-level data access layer over SQLite WAL + FTS5."""

    def __init__(self, db: Database | None = None) -> None:
        self.db = db or get_db()

    # ------------------------------------------------------------------
    # Raw Items
    # ------------------------------------------------------------------
    def upsert_raw_items(self, items: list[dict[str, Any]]) -> int:
        if not items:
            return 0
        with self.db.write_conn() as conn:
            conn.executemany(
                """
                INSERT INTO raw_items (
                    source_type, source_item_id, url, canonical_url, title,
                    summary_raw, author, author_handle, published_at, fetched_at,
                    metrics_json, extracted_keys, canonical_id
                ) VALUES (
                    :source_type, :source_item_id, :url, :canonical_url, :title,
                    :summary_raw, :author, :author_handle, :published_at, :fetched_at,
                    :metrics_json, :extracted_keys, :canonical_id
                )
                ON CONFLICT(source_type, source_item_id) DO UPDATE SET
                    url = excluded.url,
                    canonical_url = COALESCE(excluded.canonical_url, raw_items.canonical_url),
                    title = excluded.title,
                    summary_raw = COALESCE(excluded.summary_raw, raw_items.summary_raw),
                    author = COALESCE(excluded.author, raw_items.author),
                    author_handle = COALESCE(excluded.author_handle, raw_items.author_handle),
                    fetched_at = excluded.fetched_at,
                    metrics_json = excluded.metrics_json,
                    extracted_keys = excluded.extracted_keys,
                    canonical_id = COALESCE(excluded.canonical_id, raw_items.canonical_id)
                """,
                items,
            )
        return len(items)

    def link_raw_items_to_canonical(self, pairs: list[tuple[str, str, str]]) -> None:
        """Update raw_items.canonical_id for (canonical_id, source_type, source_item_id)."""
        if not pairs:
            return
        with self.db.write_conn() as conn:
            conn.executemany(
                """
                UPDATE raw_items
                SET canonical_id = ?
                WHERE source_type = ? AND source_item_id = ?
                """,
                pairs,
            )

    def get_recent_selected_keys(self, days: int = 7, exclude_date: str | None = None) -> set[str]:
        """Return canonical_ids already selected in the last N days (to avoid re-pushing)."""
        cutoff = (datetime.now().astimezone() - timedelta(days=days)).strftime("%Y-%m-%d")
        with self.db.read_conn() as conn:
            if exclude_date:
                rows = conn.execute(
                    """
                    SELECT canonical_id FROM canonical_items
                    WHERE is_selected = 1 AND digest_date >= ? AND digest_date != ?
                    """,
                    (cutoff, exclude_date),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT canonical_id FROM canonical_items
                    WHERE is_selected = 1 AND digest_date >= ?
                    """,
                    (cutoff,),
                ).fetchall()
            return {r["canonical_id"] for r in rows}

    # ------------------------------------------------------------------
    # Repo Star Snapshots
    # ------------------------------------------------------------------
    def record_star_snapshots(self, snapshots: list[dict[str, Any]]) -> None:
        if not snapshots:
            return
        with self.db.write_conn() as conn:
            conn.executemany(
                """
                INSERT INTO repo_star_snapshots (
                    repo_full_name, snapshot_date, stars, forks, open_issues, repo_created_at, primary_lang
                ) VALUES (
                    :repo_full_name, :snapshot_date, :stars, :forks, :open_issues, :repo_created_at, :primary_lang
                )
                ON CONFLICT(repo_full_name, snapshot_date) DO UPDATE SET
                    stars = excluded.stars,
                    forks = excluded.forks,
                    open_issues = excluded.open_issues,
                    primary_lang = COALESCE(excluded.primary_lang, repo_star_snapshots.primary_lang)
                """,
                snapshots,
            )

    def get_previous_star_snapshot(self, repo_full_name: str, before_date: str) -> dict[str, Any] | None:
        with self.db.read_conn() as conn:
            row = conn.execute(
                """
                SELECT repo_full_name, snapshot_date, stars, forks, open_issues, repo_created_at
                FROM repo_star_snapshots
                WHERE repo_full_name = ? AND snapshot_date < ?
                ORDER BY snapshot_date DESC
                LIMIT 1
                """,
                (repo_full_name.lower(), before_date),
            ).fetchone()
            return dict(row) if row else None

    def get_star_sparkline(self, repo_full_name: str, current_stars: int, delta_24h: int) -> list[int]:
        """Return up to 7-point star series from local snapshots (synthesizing smooth ramp if < 3 points)."""
        with self.db.read_conn() as conn:
            rows = conn.execute(
                """
                SELECT stars FROM repo_star_snapshots
                WHERE repo_full_name = ?
                ORDER BY snapshot_date DESC
                LIMIT 7
                """,
                (repo_full_name.lower(),),
            ).fetchall()
        pts = [int(r["stars"]) for r in reversed(rows)]
        if len(pts) >= 3:
            if pts[-1] != current_stars and current_stars > 0:
                pts[-1] = current_stars
            return pts
        if current_stars <= 0:
            return []
        # Build a clean 7-point monotonic series reflecting real current_stars & 24h delta
        prev_day = max(0, current_stars - max(0, delta_24h))
        start_val = max(0, int(prev_day * 0.55))
        series = []
        for idx in range(5):
            frac = idx / 5.0
            val = int(start_val + (prev_day - start_val) * (frac ** 1.4))
            series.append(max(0, val))
        series.append(prev_day)
        series.append(current_stars)
        return series

    # ------------------------------------------------------------------
    # Canonical Items + FTS5
    # ------------------------------------------------------------------
    def _sync_fts_row(self, conn: sqlite3.Connection, canonical_id: str) -> None:
        conn.execute("DELETE FROM canonical_items_fts WHERE canonical_id = ?", (canonical_id,))
        row = conn.execute(
            """
            SELECT c.canonical_id, c.primary_title, c.title_zh, c.one_liner, c.sub_tags_json,
                   COALESCE(ua.user_note, '') AS user_note
            FROM canonical_items c
            LEFT JOIN user_actions ua ON c.canonical_id = ua.canonical_id
            WHERE c.canonical_id = ?
            """,
            (canonical_id,),
        ).fetchone()
        if not row:
            return
        tags = _safe_json_loads(row["sub_tags_json"], [])
        tags_text = " ".join(str(t) for t in tags) if isinstance(tags, list) else ""
        conn.execute(
            """
            INSERT INTO canonical_items_fts (
                canonical_id, primary_title, title_zh, one_liner, sub_tags_text, user_note
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                row["canonical_id"],
                row["primary_title"] or "",
                row["title_zh"] or "",
                row["one_liner"] or "",
                tags_text,
                row["user_note"] or "",
            ),
        )

    def save_canonical_items(self, digest_date: str, items: list[dict[str, Any]], reset_selection_for_date: bool = True) -> None:
        if not items:
            return
        now = utc_now_iso()
        with self.db.write_conn() as conn:
            if reset_selection_for_date:
                conn.execute(
                    "UPDATE canonical_items SET is_selected = 0 WHERE digest_date = ?",
                    (digest_date,),
                )
            for item in items:
                payload = {
                    "canonical_id": item["canonical_id"],
                    "digest_date": digest_date,
                    "primary_title": item.get("primary_title") or "Untitled",
                    "title_zh": item.get("title_zh") or item.get("primary_title") or "Untitled",
                    "subtitle": item.get("subtitle") or "",
                    "one_liner": item.get("one_liner") or "",
                    "why_it_matters_json": json.dumps(item.get("why_it_matters") or [], ensure_ascii=False),
                    "mechanism_note": item.get("mechanism_note") or "",
                    "track": item.get("track") or "creative",
                    "sub_tags_json": json.dumps(item.get("sub_tags") or [], ensure_ascii=False),
                    "repro_difficulty": int(item.get("repro_difficulty") or 3),
                    "repro_note": item.get("repro_note") or "",
                    "read_time_min": int(item.get("read_time_min") or 3),
                    "links_json": json.dumps(sanitize_links_dict(item.get("links") or {}), ensure_ascii=False),
                    "source_types_json": json.dumps(item.get("source_types") or [], ensure_ascii=False),
                    "resonance_count": int(item.get("resonance_count") or 1),
                    "resonance_timeline_json": json.dumps(item.get("resonance_timeline") or [], ensure_ascii=False),
                    "stars": int(item.get("stars") or 0),
                    "star_delta_24h": int(item.get("star_delta_24h") or 0),
                    "sparkline_json": json.dumps(item.get("sparkline") or [], ensure_ascii=False),
                    "art_seed": item.get("art_seed") or "agent",
                    "score_velocity": float(item.get("score_velocity") or 0.0),
                    "score_pedigree": float(item.get("score_pedigree") or 0.0),
                    "score_resonance": float(item.get("score_resonance") or 0.0),
                    "score_novelty": float(item.get("score_novelty") or 0.0),
                    "score_llm_algo": float(item.get("score_llm_algo") or 0.0),
                    "score_llm_creative": float(item.get("score_llm_creative") or 0.0),
                    "slop_penalty": float(item.get("slop_penalty") or 0.0),
                    "score_stage1": float(item.get("score_stage1") or 0.0),
                    "score_final": float(item.get("score_final") or 0.0),
                    "is_selected": 1 if item.get("is_selected") else 0,
                    "llm_model_used": item.get("llm_model_used") or "local-heuristic-fallback",
                    "media_thumb_path": item.get("media_thumb_path"),
                    "merge_audit_json": json.dumps(item.get("merge_audit") or {}, ensure_ascii=False),
                    "created_at": item.get("created_at") or now,
                    "updated_at": now,
                }
                conn.execute(
                    """
                    INSERT INTO canonical_items (
                        canonical_id, digest_date, primary_title, title_zh, subtitle,
                        one_liner, why_it_matters_json, mechanism_note, track, sub_tags_json,
                        repro_difficulty, repro_note, read_time_min, links_json, source_types_json,
                        resonance_count, resonance_timeline_json, stars, star_delta_24h, sparkline_json,
                        art_seed, score_velocity, score_pedigree, score_resonance, score_novelty,
                        score_llm_algo, score_llm_creative, slop_penalty, score_stage1, score_final,
                        is_selected, llm_model_used, media_thumb_path, merge_audit_json,
                        created_at, updated_at
                    ) VALUES (
                        :canonical_id, :digest_date, :primary_title, :title_zh, :subtitle,
                        :one_liner, :why_it_matters_json, :mechanism_note, :track, :sub_tags_json,
                        :repro_difficulty, :repro_note, :read_time_min, :links_json, :source_types_json,
                        :resonance_count, :resonance_timeline_json, :stars, :star_delta_24h, :sparkline_json,
                        :art_seed, :score_velocity, :score_pedigree, :score_resonance, :score_novelty,
                        :score_llm_algo, :score_llm_creative, :slop_penalty, :score_stage1, :score_final,
                        :is_selected, :llm_model_used, :media_thumb_path, :merge_audit_json,
                        :created_at, :updated_at
                    )
                    ON CONFLICT(canonical_id) DO UPDATE SET
                        digest_date = excluded.digest_date,
                        primary_title = excluded.primary_title,
                        title_zh = excluded.title_zh,
                        subtitle = excluded.subtitle,
                        one_liner = excluded.one_liner,
                        why_it_matters_json = excluded.why_it_matters_json,
                        mechanism_note = excluded.mechanism_note,
                        track = excluded.track,
                        sub_tags_json = excluded.sub_tags_json,
                        repro_difficulty = excluded.repro_difficulty,
                        repro_note = excluded.repro_note,
                        read_time_min = excluded.read_time_min,
                        links_json = excluded.links_json,
                        source_types_json = excluded.source_types_json,
                        resonance_count = excluded.resonance_count,
                        resonance_timeline_json = excluded.resonance_timeline_json,
                        stars = excluded.stars,
                        star_delta_24h = excluded.star_delta_24h,
                        sparkline_json = excluded.sparkline_json,
                        art_seed = excluded.art_seed,
                        score_velocity = excluded.score_velocity,
                        score_pedigree = excluded.score_pedigree,
                        score_resonance = excluded.score_resonance,
                        score_novelty = excluded.score_novelty,
                        score_llm_algo = excluded.score_llm_algo,
                        score_llm_creative = excluded.score_llm_creative,
                        slop_penalty = excluded.slop_penalty,
                        score_stage1 = excluded.score_stage1,
                        score_final = excluded.score_final,
                        is_selected = excluded.is_selected,
                        llm_model_used = excluded.llm_model_used,
                        media_thumb_path = COALESCE(excluded.media_thumb_path, canonical_items.media_thumb_path),
                        merge_audit_json = excluded.merge_audit_json,
                        updated_at = excluded.updated_at
                    WHERE NOT (
                        (
                            (canonical_items.is_selected = 1 AND canonical_items.digest_date < excluded.digest_date)
                            OR EXISTS (
                                SELECT 1 FROM user_actions ua
                                WHERE ua.canonical_id = canonical_items.canonical_id AND ua.is_bookmarked = 1
                            )
                        )
                        AND (
                            excluded.is_selected = 0
                            OR excluded.score_final <= 0
                            OR trim(COALESCE(excluded.title_zh, '')) = ''
                            OR trim(COALESCE(excluded.one_liner, '')) = ''
                        )
                    )
                    """,
                    payload,
                )
                self._sync_fts_row(conn, payload["canonical_id"])

    # ------------------------------------------------------------------
    # Digest Query
    # ------------------------------------------------------------------
    def get_available_dates(self) -> list[str]:
        with self.db.read_conn() as conn:
            rows = conn.execute(
                """
                SELECT DISTINCT digest_date
                FROM canonical_items
                WHERE is_selected = 1
                ORDER BY digest_date DESC
                LIMIT 60
                """
            ).fetchall()
            return [r["digest_date"] for r in rows]

    def has_synced_date(self, digest_date: str) -> bool:
        """Return True if canonical_items has at least 1 selected item for digest_date."""
        with self.db.read_conn() as conn:
            row = conn.execute(
                """
                SELECT 1
                FROM canonical_items
                WHERE digest_date = ? AND is_selected = 1
                LIMIT 1
                """,
                (digest_date,),
            ).fetchone()
            return row is not None

    def get_item_detail(self, canonical_id: str) -> dict[str, Any] | None:
        """Return full formatted canonical item together with its linked raw_items."""
        with self.db.read_conn() as conn:
            row = conn.execute(
                f"{_ITEM_SELECT_SQL} WHERE c.canonical_id = ? LIMIT 1",
                (canonical_id,),
            ).fetchone()
            if not row:
                return None

            item = _format_item_row(row)
            raw_rows = conn.execute(
                """
                SELECT source_type, source_item_id, url, canonical_url, title,
                       summary_raw, author, author_handle, published_at, fetched_at,
                       metrics_json, extracted_keys
                FROM raw_items
                WHERE canonical_id = ?
                ORDER BY published_at ASC
                """,
                (canonical_id,),
            ).fetchall()

        raw_items: list[dict[str, Any]] = []
        for r in raw_rows:
            raw_items.append(
                {
                    "source_type": r["source_type"],
                    "source_item_id": r["source_item_id"],
                    "url": sanitize_http_url(r["url"]),
                    "canonical_url": sanitize_http_url(r["canonical_url"] or r["url"]),
                    "title": r["title"] or "",
                    "summary_raw": r["summary_raw"] or "",
                    "author": r["author"] or "",
                    "author_handle": r["author_handle"] or "",
                    "published_at": r["published_at"] or "",
                    "fetched_at": r["fetched_at"] or "",
                    "metrics": _safe_json_loads(r["metrics_json"], {}),
                    "extracted_keys": _safe_json_loads(r["extracted_keys"], []),
                }
            )

        item["raw_items"] = raw_items
        return item

    def update_item_localized_fields(
        self,
        canonical_id: str,
        *,
        title_display: str,
        one_liner: str,
        why_it_matters: list[str],
        mechanism_note: str,
        sub_tags: list[str],
    ) -> bool:
        """Update ONLY localized display fields and sync FTS5, preserving user_actions/scores/thumbs/selection."""
        now = utc_now_iso()
        clean_why = [str(b).strip() for b in (why_it_matters or []) if str(b).strip()][:5]
        clean_tags = [str(t).strip().lstrip("#") for t in (sub_tags or []) if str(t).strip()][:6]
        with self.db.write_conn() as conn:
            cur = conn.execute(
                """
                UPDATE canonical_items
                SET title_zh = ?,
                    one_liner = ?,
                    why_it_matters_json = ?,
                    mechanism_note = ?,
                    sub_tags_json = ?,
                    updated_at = ?
                WHERE canonical_id = ?
                """,
                (
                    (title_display or "").strip(),
                    (one_liner or "").strip(),
                    json.dumps(clean_why, ensure_ascii=False),
                    (mechanism_note or "").strip(),
                    json.dumps(clean_tags, ensure_ascii=False),
                    now,
                    canonical_id,
                ),
            )
            if cur.rowcount <= 0:
                return False
            self._sync_fts_row(conn, canonical_id)
        return True

    # ------------------------------------------------------------------
    # Item Deep Dives (On-Demand Single-Card Technical Breakdown)
    # ------------------------------------------------------------------
    def get_item_deep_dive(self, canonical_id: str, lang: str = "zh") -> dict[str, Any] | None:
        """Return cached deep dive for (canonical_id, lang) or None if not generated yet."""
        norm_lang = "en" if str(lang or "zh").strip().lower() == "en" else "zh"
        with self.db.read_conn() as conn:
            row = conn.execute(
                """
                SELECT canonical_id, lang, content_json, model_used, est_cost_cny, generated_at
                FROM item_deep_dives
                WHERE canonical_id = ? AND lang = ?
                LIMIT 1
                """,
                (canonical_id, norm_lang),
            ).fetchone()
            if not row:
                return None
        parsed = _safe_json_loads(row["content_json"], {})
        return {
            "canonical_id": row["canonical_id"],
            "lang": row["lang"],
            "cached": True,
            "model_used": row["model_used"] or "",
            "est_cost_cny": round(float(row["est_cost_cny"] or 0.0), 4),
            "generated_at": row["generated_at"],
            "content": parsed if isinstance(parsed, dict) else {},
        }

    def save_item_deep_dive(
        self,
        canonical_id: str,
        lang: str,
        content: dict[str, Any],
        model_used: str,
        est_cost_cny: float,
    ) -> dict[str, Any]:
        """Upsert a generated deep dive for (canonical_id, lang) and return the stored payload."""
        norm_lang = "en" if str(lang or "zh").strip().lower() == "en" else "zh"
        generated_at = local_now_iso()
        est_cost = round(float(est_cost_cny or 0.0), 4)
        content_json = json.dumps(content or {}, ensure_ascii=False)
        with self.db.write_conn() as conn:
            conn.execute(
                """
                INSERT INTO item_deep_dives (
                    canonical_id, lang, content_json, model_used, est_cost_cny, generated_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(canonical_id, lang) DO UPDATE SET
                    content_json = excluded.content_json,
                    model_used = excluded.model_used,
                    est_cost_cny = excluded.est_cost_cny,
                    generated_at = excluded.generated_at
                """,
                (
                    canonical_id,
                    norm_lang,
                    content_json,
                    str(model_used or ""),
                    est_cost,
                    generated_at,
                ),
            )
        return {
            "canonical_id": canonical_id,
            "lang": norm_lang,
            "cached": False,
            "model_used": str(model_used or ""),
            "est_cost_cny": est_cost,
            "generated_at": generated_at,
            "content": content or {},
        }

    def get_digest(
        self,
        date: str = "latest",
        track: str = "all",
        source: str = "all",
        sort: str = "score",
        q: str = "",
    ) -> dict[str, Any]:
        settings = load_settings()
        available_dates = self.get_available_dates()

        if date == "latest" or not date:
            digest_date = available_dates[0] if available_dates else today_date_str()
        else:
            digest_date = date

        # Issue number = chronological rank among available dates (1-indexed)
        if digest_date in available_dates:
            ordered_asc = list(reversed(available_dates))
            issue_number = ordered_asc.index(digest_date) + 1
        else:
            issue_number = max(1, len(available_dates))

        with self.db.read_conn() as conn:
            clauses = ["c.digest_date = ?", "c.is_selected = 1"]
            params: list[Any] = [digest_date]

            if track == "creative":
                clauses.append("c.track IN ('creative', 'hybrid')")
            elif track == "algorithmic":
                clauses.append("c.track IN ('algorithmic', 'hybrid')")
            elif track == "hybrid":
                clauses.append("c.track = 'hybrid'")
            elif track == "breakout":
                clauses.append("(c.star_delta_24h >= 30 OR c.score_velocity >= 65)")

            if source and source != "all":
                safe_src = _escape_like(source.strip())
                clauses.append("c.source_types_json LIKE ? ESCAPE '\\'")
                params.append(f'%"{safe_src}"%')

            order_map = {
                "score": "c.score_final DESC, c.resonance_count DESC",
                "velocity": "c.star_delta_24h DESC, c.score_velocity DESC, c.score_final DESC",
                "recent": "c.updated_at DESC, c.score_final DESC",
                "resonance": "c.resonance_count DESC, c.score_final DESC",
            }
            order_sql = order_map.get(sort, order_map["score"])

            q_clean = (q or "").replace("\x00", "").strip()
            fts_expr = _sanitize_fts_query(q_clean)
            if fts_expr:
                fts_clauses = [
                    *clauses,
                    "c.canonical_id IN (SELECT canonical_id FROM canonical_items_fts WHERE canonical_items_fts MATCH ?)",
                ]
                rows = conn.execute(
                    f"{_ITEM_SELECT_SQL} WHERE {' AND '.join(fts_clauses)} ORDER BY {order_sql}",
                    [*params, fts_expr],
                ).fetchall()
                # FTS5 unicode61 does not tokenize CJK substrings; fall back seamlessly to escaped LIKE
                if not rows and _has_cjk(q_clean):
                    like_pat = f"%{_escape_like(q_clean)}%"
                    like_clauses = [
                        *clauses,
                        "(c.primary_title LIKE ? ESCAPE '\\' OR c.title_zh LIKE ? ESCAPE '\\' "
                        "OR c.one_liner LIKE ? ESCAPE '\\' OR c.sub_tags_json LIKE ? ESCAPE '\\' "
                        "OR COALESCE(ua.user_note, '') LIKE ? ESCAPE '\\')",
                    ]
                    rows = conn.execute(
                        f"{_ITEM_SELECT_SQL} WHERE {' AND '.join(like_clauses)} ORDER BY {order_sql}",
                        [*params, like_pat, like_pat, like_pat, like_pat, like_pat],
                    ).fetchall()
            elif q_clean:
                like_pat = f"%{_escape_like(q_clean)}%"
                like_clauses = [
                    *clauses,
                    "(c.primary_title LIKE ? ESCAPE '\\' OR c.title_zh LIKE ? ESCAPE '\\' "
                    "OR c.one_liner LIKE ? ESCAPE '\\' OR c.sub_tags_json LIKE ? ESCAPE '\\')",
                ]
                rows = conn.execute(
                    f"{_ITEM_SELECT_SQL} WHERE {' AND '.join(like_clauses)} ORDER BY {order_sql}",
                    [*params, like_pat, like_pat, like_pat, like_pat],
                ).fetchall()
            else:
                sql = f"{_ITEM_SELECT_SQL} WHERE {' AND '.join(clauses)} ORDER BY {order_sql}"
                rows = conn.execute(sql, params).fetchall()
            items = [_format_item_row(r) for r in rows]

            # Summary stats for this digest date
            selected_rows = conn.execute(
                """
                SELECT resonance_count, star_delta_24h, llm_model_used
                FROM canonical_items
                WHERE digest_date = ? AND is_selected = 1
                """,
                (digest_date,),
            ).fetchall()

            total_canonical = conn.execute(
                "SELECT COUNT(*) AS cnt FROM canonical_items WHERE digest_date = ?",
                (digest_date,),
            ).fetchone()["cnt"]

            slop_filtered = conn.execute(
                "SELECT COUNT(*) AS cnt FROM canonical_items WHERE digest_date = ? AND slop_penalty >= 20",
                (digest_date,),
            ).fetchone()["cnt"]

            total_raw = conn.execute(
                "SELECT COUNT(*) AS cnt FROM raw_items WHERE substr(fetched_at, 1, 10) = ?",
                (digest_date,),
            ).fetchone()["cnt"]
            if total_raw == 0:
                total_raw = conn.execute("SELECT COUNT(*) AS cnt FROM raw_items").fetchone()["cnt"]

            cost_row = conn.execute(
                """
                SELECT
                    COALESCE(SUM(est_cost_cny), 0.0) AS cost,
                    MAX(started_at) AS last_sync
                FROM source_runs
                WHERE substr(started_at, 1, 10) = ?
                """,
                (digest_date,),
            ).fetchone()

            last_sync_at = cost_row["last_sync"]
            if not last_sync_at:
                latest_run = conn.execute(
                    "SELECT MAX(started_at) AS last_sync FROM source_runs"
                ).fetchone()
                last_sync_at = latest_run["last_sync"]

            # Determine active llm_mode string
            llm_mode = None
            for sr in selected_rows:
                if sr["llm_model_used"]:
                    llm_mode = sr["llm_model_used"]
                    break
            if not llm_mode:
                if settings.is_llm_configured():
                    if (settings.llm_provider or "gemini").strip().lower() == "gemini":
                        llm_mode = settings.gemini_model
                    else:
                        llm_mode = settings.openai_model or "openai-compat"
                else:
                    llm_mode = "local-heuristic-fallback"

            resonance_3plus = sum(1 for r in selected_rows if int(r["resonance_count"] or 0) >= 3)
            total_star_delta = sum(int(r["star_delta_24h"] or 0) for r in selected_rows)

        return {
            "digest_date": digest_date,
            "available_dates": available_dates if available_dates else [digest_date],
            "issue_number": issue_number,
            "summary_stats": {
                "total_raw": int(total_raw),
                "total_canonical": int(total_canonical),
                "selected_count": len(selected_rows),
                "resonance_3plus": int(resonance_3plus),
                "total_star_delta_24h": int(total_star_delta),
                "slop_filtered": int(slop_filtered),
                "est_cost_cny": round(float(cost_row["cost"] or 0.0), 4),
                "llm_mode": llm_mode,
                "gemini_key_configured": bool(settings.effective_gemini_key()),
                "is_llm_configured": settings.is_llm_configured(),
                "last_sync_at": last_sync_at,
            },
            "items": items,
        }

    # ------------------------------------------------------------------
    # User Actions
    # ------------------------------------------------------------------
    def update_user_action(self, canonical_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
        now = utc_now_iso()
        with self.db.write_conn() as conn:
            exists = conn.execute(
                "SELECT 1 FROM canonical_items WHERE canonical_id = ?",
                (canonical_id,),
            ).fetchone()
            if not exists:
                return None

            existing = conn.execute(
                "SELECT * FROM user_actions WHERE canonical_id = ?",
                (canonical_id,),
            ).fetchone()

            state = {
                "is_read": int(existing["is_read"]) if existing else 0,
                "is_bookmarked": int(existing["is_bookmarked"]) if existing else 0,
                "repro_status": existing["repro_status"] if existing else "none",
                "feedback": int(existing["feedback"]) if existing else 0,
                "user_note": existing["user_note"] if existing else "",
            }

            if "is_read" in updates and updates["is_read"] is not None:
                state["is_read"] = 1 if updates["is_read"] else 0
            if "is_bookmarked" in updates and updates["is_bookmarked"] is not None:
                state["is_bookmarked"] = 1 if updates["is_bookmarked"] else 0
            if "repro_status" in updates and updates["repro_status"] is not None:
                val = str(updates["repro_status"])
                if val in {"none", "want_to_try", "reproduced"}:
                    state["repro_status"] = val
            if "feedback" in updates and updates["feedback"] is not None:
                fb = int(updates["feedback"])
                state["feedback"] = max(-1, min(1, fb))
            if "user_note" in updates and updates["user_note"] is not None:
                state["user_note"] = str(updates["user_note"])

            conn.execute(
                """
                INSERT INTO user_actions (
                    canonical_id, is_read, is_bookmarked, repro_status, feedback, user_note, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(canonical_id) DO UPDATE SET
                    is_read = excluded.is_read,
                    is_bookmarked = excluded.is_bookmarked,
                    repro_status = excluded.repro_status,
                    feedback = excluded.feedback,
                    user_note = excluded.user_note,
                    updated_at = excluded.updated_at
                """,
                (
                    canonical_id,
                    state["is_read"],
                    state["is_bookmarked"],
                    state["repro_status"],
                    state["feedback"],
                    state["user_note"],
                    now,
                ),
            )
            self._sync_fts_row(conn, canonical_id)

        return {
            "is_read": bool(state["is_read"]),
            "is_bookmarked": bool(state["is_bookmarked"]),
            "repro_status": state["repro_status"],
            "feedback": state["feedback"],
            "user_note": state["user_note"],
        }

    # ------------------------------------------------------------------
    # Split Mis-Merge
    # ------------------------------------------------------------------
    def split_canonical_item(self, canonical_id: str) -> dict[str, Any] | None:
        now = utc_now_iso()
        with self.db.write_conn() as conn:
            parent = conn.execute(
                "SELECT * FROM canonical_items WHERE canonical_id = ?",
                (canonical_id,),
            ).fetchone()
            if not parent:
                return None

            raw_rows = conn.execute(
                "SELECT * FROM raw_items WHERE canonical_id = ? ORDER BY published_at ASC",
                (canonical_id,),
            ).fetchall()

            if len(raw_rows) < 2:
                return {"ok": True, "canonical_id": canonical_id, "split_count": 1, "new_ids": [canonical_id]}

            # Preserve parent user_actions (bookmarks, repro_status, feedback, user_note) BEFORE parent deletion
            parent_action = conn.execute(
                """
                SELECT is_read, is_bookmarked, repro_status, feedback, user_note, updated_at
                FROM user_actions
                WHERE canonical_id = ?
                """,
                (canonical_id,),
            ).fetchone()

            new_ids: list[str] = []
            for idx, r in enumerate(raw_rows):
                digest_hash = hashlib.sha1(
                    f"{r['source_type']}:{r['source_item_id']}:{idx}".encode("utf-8")
                ).hexdigest()[:12]
                new_id = f"{r['source_type']}_{digest_hash}"
                new_ids.append(new_id)

                metrics = _safe_json_loads(r["metrics_json"], {})
                stars = int(metrics.get("stars", 0) or 0)
                delta_24h = int(metrics.get("star_delta_24h", 0) or 0)

                link_key = {
                    "github": "github",
                    "arxiv": "arxiv",
                    "hf_paper": "arxiv",
                    "hf_space": "demo",
                    "x": "x",
                    "hn": "hn",
                }.get(r["source_type"], "web")
                links = sanitize_links_dict({link_key: r["canonical_url"] or r["url"]})

                summary_text = (r["summary_raw"] or "").strip()
                one_liner = summary_text[:180] if summary_text else (parent["one_liner"] or r["title"])

                timeline = [
                    {
                        "time": (r["published_at"] or now)[11:16] or "08:00",
                        "source": r["source_type"],
                        "label": r["source_type"].upper(),
                        "detail": f"拆分自合并卡 ({r['source_type']})",
                    }
                ]
                audit = {
                    "split_from": canonical_id,
                    "raw_source_ids": [f"{r['source_type']}:{r['source_item_id']}"],
                    "merge_edges": [],
                }

                conn.execute(
                    """
                    INSERT OR REPLACE INTO canonical_items (
                        canonical_id, digest_date, primary_title, title_zh, subtitle,
                        one_liner, why_it_matters_json, mechanism_note, track, sub_tags_json,
                        repro_difficulty, repro_note, read_time_min, links_json, source_types_json,
                        resonance_count, resonance_timeline_json, stars, star_delta_24h, sparkline_json,
                        art_seed, score_velocity, score_pedigree, score_resonance, score_novelty,
                        score_llm_algo, score_llm_creative, slop_penalty, score_stage1, score_final,
                        is_selected, llm_model_used, media_thumb_path, merge_audit_json,
                        created_at, updated_at
                    ) VALUES (
                        ?, ?, ?, ?, ?,
                        ?, ?, ?, ?, ?,
                        ?, ?, ?, ?, ?,
                        1, ?, ?, ?, ?,
                        ?, ?, ?, 20.0, ?,
                        ?, ?, ?, ?, ?,
                        ?, ?, ?, ?,
                        ?, ?
                    )
                    """,
                    (
                        new_id,
                        parent["digest_date"],
                        r["title"],
                        r["title"],
                        f"{r['source_type']} · {r['author'] or r['author_handle'] or 'independent'}",
                        one_liner,
                        parent["why_it_matters_json"] or "[]",
                        parent["mechanism_note"] or "",
                        parent["track"],
                        parent["sub_tags_json"] or "[]",
                        int(parent["repro_difficulty"] or 3),
                        parent["repro_note"] or "",
                        int(parent["read_time_min"] or 3),
                        json.dumps(links, ensure_ascii=False),
                        json.dumps([r["source_type"]], ensure_ascii=False),
                        json.dumps(timeline, ensure_ascii=False),
                        stars,
                        delta_24h,
                        "[]",
                        parent["art_seed"] or "agent",
                        float(parent["score_velocity"] or 0.0),
                        float(parent["score_pedigree"] or 0.0),
                        float(parent["score_novelty"] or 0.0),
                        float(parent["score_llm_algo"] or 0.0),
                        float(parent["score_llm_creative"] or 0.0),
                        float(parent["slop_penalty"] or 0.0),
                        float(parent["score_stage1"] or 0.0),
                        max(10.0, round(float(parent["score_final"] or 50.0) - 6.0, 1)),
                        int(parent["is_selected"] or 1),
                        parent["llm_model_used"],
                        parent["media_thumb_path"] if idx == 0 else None,
                        json.dumps(audit, ensure_ascii=False),
                        now,
                        now,
                    ),
                )
                conn.execute(
                    "UPDATE raw_items SET canonical_id = ? WHERE id = ?",
                    (new_id, r["id"]),
                )
                if parent_action is not None:
                    conn.execute(
                        """
                        INSERT INTO user_actions (
                            canonical_id, is_read, is_bookmarked, repro_status, feedback, user_note, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(canonical_id) DO UPDATE SET
                            is_read = excluded.is_read,
                            is_bookmarked = excluded.is_bookmarked,
                            repro_status = excluded.repro_status,
                            feedback = excluded.feedback,
                            user_note = excluded.user_note,
                            updated_at = excluded.updated_at
                        """,
                        (
                            new_id,
                            int(parent_action["is_read"] or 0),
                            int(parent_action["is_bookmarked"] or 0),
                            parent_action["repro_status"] or "none",
                            int(parent_action["feedback"] or 0),
                            parent_action["user_note"] or "",
                            parent_action["updated_at"] or now,
                        ),
                    )
                self._sync_fts_row(conn, new_id)

            conn.execute("DELETE FROM canonical_items_fts WHERE canonical_id = ?", (canonical_id,))
            conn.execute("DELETE FROM canonical_items WHERE canonical_id = ?", (canonical_id,))

        return {
            "ok": True,
            "canonical_id": canonical_id,
            "split_count": len(new_ids),
            "new_ids": new_ids,
        }

    # ------------------------------------------------------------------
    # Vault & Export
    # ------------------------------------------------------------------
    def get_vault_items(self, q: str = "") -> dict[str, Any]:
        with self.db.read_conn() as conn:
            base_clauses = ["ua.is_bookmarked = 1"]
            q_clean = (q or "").replace("\x00", "").strip()
            fts_expr = _sanitize_fts_query(q_clean)

            if fts_expr:
                clauses = [
                    *base_clauses,
                    "c.canonical_id IN (SELECT canonical_id FROM canonical_items_fts WHERE canonical_items_fts MATCH ?)",
                ]
                rows = conn.execute(
                    f"{_ITEM_SELECT_SQL} WHERE {' AND '.join(clauses)} ORDER BY ua.updated_at DESC",
                    [fts_expr],
                ).fetchall()
                # FTS5 unicode61 does not tokenize CJK substrings; fall back seamlessly to escaped LIKE
                if not rows and _has_cjk(q_clean):
                    like_pat = f"%{_escape_like(q_clean)}%"
                    like_clauses = [
                        *base_clauses,
                        "(c.primary_title LIKE ? ESCAPE '\\' OR c.title_zh LIKE ? ESCAPE '\\' "
                        "OR c.one_liner LIKE ? ESCAPE '\\' OR c.sub_tags_json LIKE ? ESCAPE '\\' "
                        "OR COALESCE(ua.user_note, '') LIKE ? ESCAPE '\\')",
                    ]
                    rows = conn.execute(
                        f"{_ITEM_SELECT_SQL} WHERE {' AND '.join(like_clauses)} ORDER BY ua.updated_at DESC",
                        [like_pat, like_pat, like_pat, like_pat, like_pat],
                    ).fetchall()
            elif q_clean:
                like_pat = f"%{_escape_like(q_clean)}%"
                like_clauses = [
                    *base_clauses,
                    "(c.primary_title LIKE ? ESCAPE '\\' OR c.title_zh LIKE ? ESCAPE '\\' "
                    "OR c.one_liner LIKE ? ESCAPE '\\' OR COALESCE(ua.user_note, '') LIKE ? ESCAPE '\\')",
                ]
                rows = conn.execute(
                    f"{_ITEM_SELECT_SQL} WHERE {' AND '.join(like_clauses)} ORDER BY ua.updated_at DESC",
                    [like_pat, like_pat, like_pat, like_pat],
                ).fetchall()
            else:
                rows = conn.execute(
                    f"{_ITEM_SELECT_SQL} WHERE {' AND '.join(base_clauses)} ORDER BY ua.updated_at DESC",
                    [],
                ).fetchall()
            items = [_format_item_row(r) for r in rows]
        return {"total": len(items), "items": items}

    def export_vault_markdown(self) -> str:
        vault = self.get_vault_items()
        today = today_date_str()
        lines = [
            f"# AI Pulse 灵感收藏库 ({today})",
            "",
            f"> 共收藏 **{vault['total']}** 条精选 AI 灵感 · 导出自本地 AI Pulse Vault",
            "",
        ]
        for idx, item in enumerate(vault["items"], start=1):
            lines.append(f"## {idx}. {item['title_zh']}")
            if item["primary_title"] and item["primary_title"] != item["title_zh"]:
                lines.append(f"- **原标题**：{item['primary_title']}")
            lines.append(
                f"- **赛道**：`{item['track']}` | **综合分**：`{item['scores']['final']}` | **日期**：`{item['digest_date']}`"
            )
            if item["sub_tags"]:
                lines.append("- **标签**：" + " ".join(f"`#{t}`" for t in item["sub_tags"]))
            if item["one_liner"]:
                lines.append(f"- **一句话看点**：{item['one_liner']}")
            if item["why_it_matters"]:
                lines.append("- **核心价值**：")
                for bullet in item["why_it_matters"]:
                    lines.append(f"  - {bullet}")
            if item["repro_note"]:
                lines.append(
                    f"- **上手门槛**：{'★' * item['repro_difficulty']}{'☆' * (5 - item['repro_difficulty'])} ({item['repro_note']})"
                )
            link_parts: list[str] = []
            for k, v in item["links"].items():
                safe_v = sanitize_http_url(v)
                if safe_v:
                    safe_label = str(k).upper().replace("[", "").replace("]", "")
                    link_parts.append(f"[{safe_label}]({_md_escape_url(safe_v)})")
            if link_parts:
                lines.append("- **传送门**：" + " · ".join(link_parts))
            ua = item["user_action"]
            if ua.get("repro_status") and ua["repro_status"] != "none":
                lines.append(f"- **复现状态**：`{ua['repro_status']}`")
            if ua.get("user_note"):
                note_lines = "\n".join(f"  > {ln}" for ln in str(ua["user_note"]).splitlines())
                lines.append(f"- **个人笔记**：\n{note_lines}")
            lines.append("")
        return "\n".join(lines)

    # ------------------------------------------------------------------
    # Source Runs & System Status
    # ------------------------------------------------------------------
    def record_source_run(
        self,
        run_id: str,
        stage: str,
        status: str,
        items_count: int = 0,
        duration_ms: int = 0,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        est_cost_cny: float = 0.0,
        error_message: str | None = None,
    ) -> None:
        with self.db.write_conn() as conn:
            conn.execute(
                """
                INSERT INTO source_runs (
                    run_id, stage, status, items_count, duration_ms,
                    prompt_tokens, completion_tokens, est_cost_cny, error_message, started_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    stage,
                    status,
                    int(items_count),
                    int(duration_ms),
                    int(prompt_tokens),
                    int(completion_tokens),
                    float(est_cost_cny),
                    error_message,
                    local_now_iso(),
                ),
            )

    def get_system_status(self) -> dict[str, Any]:
        from backend import __version__

        settings = load_settings()
        today = today_date_str()
        source_labels = {
            "github": "GitHub Breakout & Trending",
            "hf_arxiv": "arXiv + HF Daily Papers & Spaces",
            "community": "Hacker News + Official Lab RSS",
            "x": "X / Bluesky Signal Stream",
            "fuse_score": "Fusion & LLM Evaluation",
        }

        with self.db.read_conn() as conn:
            total_raw = conn.execute("SELECT COUNT(*) AS cnt FROM raw_items").fetchone()["cnt"]
            total_canonical = conn.execute("SELECT COUNT(*) AS cnt FROM canonical_items").fetchone()["cnt"]
            bookmarked = conn.execute(
                "SELECT COUNT(*) AS cnt FROM user_actions WHERE is_bookmarked = 1"
            ).fetchone()["cnt"]

            tok = conn.execute(
                """
                SELECT
                    COALESCE(SUM(prompt_tokens), 0) AS p_tok,
                    COALESCE(SUM(completion_tokens), 0) AS c_tok,
                    COALESCE(SUM(est_cost_cny), 0.0) AS cost
                FROM source_runs
                WHERE substr(started_at, 1, 10) = ?
                """,
                (today,),
            ).fetchone()

            sources = []
            for key, label in source_labels.items():
                row = conn.execute(
                    """
                    SELECT status, items_count, duration_ms, started_at, error_message
                    FROM source_runs
                    WHERE stage = ?
                    ORDER BY id DESC
                    LIMIT 1
                    """,
                    (key,),
                ).fetchone()
                if row:
                    sources.append(
                        {
                            "key": key,
                            "name": label,
                            "status": row["status"],
                            "items_count": int(row["items_count"] or 0),
                            "duration_ms": int(row["duration_ms"] or 0),
                            "last_run_at": row["started_at"],
                            "error": row["error_message"],
                        }
                    )
                else:
                    sources.append(
                        {
                            "key": key,
                            "name": label,
                            "status": "idle",
                            "items_count": 0,
                            "duration_ms": 0,
                            "last_run_at": None,
                            "error": None,
                        }
                    )

        return {
            "app_version": __version__,
            "db_path": str(self.db.db_path),
            "total_raw_items": int(total_raw),
            "total_canonical_items": int(total_canonical),
            "bookmarked_count": int(bookmarked),
            "today_tokens": {
                "prompt": int(tok["p_tok"] or 0),
                "completion": int(tok["c_tok"] or 0),
                "est_cost_cny": round(float(tok["cost"] or 0.0), 4),
            },
            "llm_provider": settings.llm_provider,
            "gemini_model": settings.gemini_model,
            "has_gemini_key": bool(settings.effective_gemini_key()),
            "openai_model": settings.openai_model,
            "has_openai_key": bool(settings.effective_openai_key()),
            "is_llm_configured": settings.is_llm_configured(),
            "output_language": settings.output_language,
            "x_tier": int(settings.x_tier),
            "proxy_url": settings.proxy_url,
            "sources": sources,
        }

    # ------------------------------------------------------------------
    # Weekly Digests (每周 AI 简报)
    # ------------------------------------------------------------------
    def get_recent_selected_items(self, days: int = 7, limit: int = 40) -> list[dict[str, Any]]:
        """Return formatted items from the past `days` days ordered by bookmarked + score_final,
        deduplicated by canonical_id, falling back to highest-scored canonical items if < 6 selected."""
        safe_days = max(1, int(days))
        safe_limit = max(1, int(limit))
        cutoff = (datetime.now().astimezone() - timedelta(days=safe_days)).strftime("%Y-%m-%d")

        results: list[dict[str, Any]] = []
        seen: set[str] = set()

        with self.db.read_conn() as conn:
            selected_rows = conn.execute(
                f"""
                {_ITEM_SELECT_SQL}
                WHERE c.is_selected = 1 AND c.digest_date >= ?
                ORDER BY COALESCE(ua.is_bookmarked, 0) DESC,
                         c.score_final DESC,
                         c.resonance_count DESC,
                         c.digest_date DESC
                LIMIT ?
                """,
                (cutoff, safe_limit),
            ).fetchall()

            for row in selected_rows:
                cid = row["canonical_id"]
                if cid not in seen:
                    seen.add(cid)
                    results.append(_format_item_row(row))

            # Fallback 1: highest-scored canonical items in the same window if fewer than 6 selected
            if len(results) < 6 and len(results) < safe_limit:
                fallback_window_rows = conn.execute(
                    f"""
                    {_ITEM_SELECT_SQL}
                    WHERE c.digest_date >= ?
                    ORDER BY COALESCE(ua.is_bookmarked, 0) DESC,
                             c.is_selected DESC,
                             c.score_final DESC,
                             c.resonance_count DESC,
                             c.digest_date DESC
                    LIMIT ?
                    """,
                    (cutoff, safe_limit),
                ).fetchall()
                for row in fallback_window_rows:
                    if len(results) >= safe_limit:
                        break
                    cid = row["canonical_id"]
                    if cid not in seen:
                        seen.add(cid)
                        results.append(_format_item_row(row))

            # Fallback 2: highest-scored canonical items across DB if still fewer than 6
            if len(results) < 6 and len(results) < safe_limit:
                fallback_all_rows = conn.execute(
                    f"""
                    {_ITEM_SELECT_SQL}
                    ORDER BY COALESCE(ua.is_bookmarked, 0) DESC,
                             c.is_selected DESC,
                             c.score_final DESC,
                             c.resonance_count DESC,
                             c.digest_date DESC
                    LIMIT ?
                    """,
                    (safe_limit,),
                ).fetchall()
                for row in fallback_all_rows:
                    if len(results) >= safe_limit:
                        break
                    cid = row["canonical_id"]
                    if cid not in seen:
                        seen.add(cid)
                        results.append(_format_item_row(row))

        return results[:safe_limit]

    def get_weekly_raw_stats(self, days: int = 7) -> dict[str, Any]:
        """Compute aggregate stats over the past `days` days for the weekly digest header."""
        safe_days = max(1, int(days))
        cutoff = (datetime.now().astimezone() - timedelta(days=safe_days)).strftime("%Y-%m-%d")

        with self.db.read_conn() as conn:
            days_covered = conn.execute(
                """
                SELECT COUNT(DISTINCT digest_date) AS cnt
                FROM canonical_items
                WHERE is_selected = 1 AND digest_date >= ?
                """,
                (cutoff,),
            ).fetchone()["cnt"]
            if days_covered == 0:
                days_covered = conn.execute(
                    "SELECT COUNT(DISTINCT digest_date) AS cnt FROM canonical_items WHERE digest_date >= ?",
                    (cutoff,),
                ).fetchone()["cnt"]
            if days_covered == 0:
                days_covered = conn.execute(
                    "SELECT COUNT(DISTINCT digest_date) AS cnt FROM canonical_items"
                ).fetchone()["cnt"]

            total_raw = conn.execute(
                "SELECT COUNT(*) AS cnt FROM raw_items WHERE substr(fetched_at, 1, 10) >= ?",
                (cutoff,),
            ).fetchone()["cnt"]
            if total_raw == 0:
                total_raw = conn.execute("SELECT COUNT(*) AS cnt FROM raw_items").fetchone()["cnt"]

            total_canonical = conn.execute(
                "SELECT COUNT(*) AS cnt FROM canonical_items WHERE digest_date >= ?",
                (cutoff,),
            ).fetchone()["cnt"]
            if total_canonical == 0:
                total_canonical = conn.execute("SELECT COUNT(*) AS cnt FROM canonical_items").fetchone()["cnt"]

            star_row = conn.execute(
                """
                SELECT COALESCE(SUM(star_delta_24h), 0) AS total_delta
                FROM canonical_items
                WHERE is_selected = 1 AND digest_date >= ?
                """,
                (cutoff,),
            ).fetchone()
            total_star_delta = int(star_row["total_delta"] or 0)
            if total_star_delta == 0:
                star_row_fb = conn.execute(
                    """
                    SELECT COALESCE(SUM(star_delta_24h), 0) AS total_delta
                    FROM canonical_items
                    WHERE digest_date >= ?
                    """,
                    (cutoff,),
                ).fetchone()
                total_star_delta = int(star_row_fb["total_delta"] or 0)
            if total_star_delta == 0:
                star_row_all = conn.execute(
                    "SELECT COALESCE(SUM(star_delta_24h), 0) AS total_delta FROM canonical_items WHERE is_selected = 1"
                ).fetchone()
                total_star_delta = int(star_row_all["total_delta"] or 0)

            tag_rows = conn.execute(
                """
                SELECT sub_tags_json
                FROM canonical_items
                WHERE is_selected = 1 AND digest_date >= ?
                """,
                (cutoff,),
            ).fetchall()
            if len(tag_rows) < 6:
                tag_rows = conn.execute(
                    "SELECT sub_tags_json FROM canonical_items WHERE digest_date >= ? ORDER BY score_final DESC LIMIT 40",
                    (cutoff,),
                ).fetchall()
            if not tag_rows:
                tag_rows = conn.execute(
                    "SELECT sub_tags_json FROM canonical_items ORDER BY is_selected DESC, score_final DESC LIMIT 40"
                ).fetchall()

        tag_counter: Counter[str] = Counter()
        for r in tag_rows:
            tags = _safe_json_loads(r["sub_tags_json"], [])
            if isinstance(tags, list):
                for t in tags:
                    clean_t = str(t).strip().lstrip("#")
                    if clean_t:
                        tag_counter[clean_t] += 1

        top_tags = [[tag, int(cnt)] for tag, cnt in tag_counter.most_common(8)]

        return {
            "days_covered": int(days_covered),
            "total_raw": int(total_raw),
            "total_canonical": int(total_canonical),
            "total_star_delta": int(total_star_delta),
            "top_tags": top_tags,
        }

    def save_weekly_digest(self, record: dict[str, Any]) -> None:
        """Upsert a weekly digest record into weekly_digests."""
        trends_val = record.get("trends_json")
        if trends_val is None:
            trends_val = json.dumps(record.get("trends") or [], ensure_ascii=False)
        elif not isinstance(trends_val, str):
            trends_val = json.dumps(trends_val, ensure_ascii=False)

        top_items_val = record.get("top_items_json")
        if top_items_val is None:
            top_items_val = json.dumps(record.get("top_items") or [], ensure_ascii=False)
        elif not isinstance(top_items_val, str):
            top_items_val = json.dumps(top_items_val, ensure_ascii=False)

        stats_val = record.get("stats_json")
        if stats_val is None:
            stats_val = json.dumps(record.get("stats") or {}, ensure_ascii=False)
        elif not isinstance(stats_val, str):
            stats_val = json.dumps(stats_val, ensure_ascii=False)

        payload = {
            "week_key": str(record["week_key"]),
            "week_start": str(record["week_start"]),
            "week_end": str(record["week_end"]),
            "headline": str(record.get("headline") or ""),
            "executive_summary": str(record.get("executive_summary") or ""),
            "trends_json": trends_val,
            "top_items_json": top_items_val,
            "stats_json": stats_val,
            "llm_model_used": str(record.get("llm_model_used") or "local-heuristic-fallback"),
            "est_cost_cny": float(record.get("est_cost_cny") or 0.0),
            "generated_at": str(record.get("generated_at") or local_now_iso()),
        }

        with self.db.write_conn() as conn:
            conn.execute(
                """
                INSERT INTO weekly_digests (
                    week_key, week_start, week_end, headline, executive_summary,
                    trends_json, top_items_json, stats_json, llm_model_used,
                    est_cost_cny, generated_at
                ) VALUES (
                    :week_key, :week_start, :week_end, :headline, :executive_summary,
                    :trends_json, :top_items_json, :stats_json, :llm_model_used,
                    :est_cost_cny, :generated_at
                )
                ON CONFLICT(week_key) DO UPDATE SET
                    week_start = excluded.week_start,
                    week_end = excluded.week_end,
                    headline = excluded.headline,
                    executive_summary = excluded.executive_summary,
                    trends_json = excluded.trends_json,
                    top_items_json = excluded.top_items_json,
                    stats_json = excluded.stats_json,
                    llm_model_used = excluded.llm_model_used,
                    est_cost_cny = excluded.est_cost_cny,
                    generated_at = excluded.generated_at
                """,
                payload,
            )

    def get_weekly_digest(self, week_key: str = "latest") -> dict[str, Any] | None:
        """Fetch a weekly digest and hydrate each top_items entry with its full canonical_items + user_actions dict."""
        with self.db.read_conn() as conn:
            if not week_key or week_key == "latest":
                row = conn.execute(
                    """
                    SELECT * FROM weekly_digests
                    ORDER BY week_start DESC, week_key DESC
                    LIMIT 1
                    """
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT * FROM weekly_digests WHERE week_key = ?",
                    (week_key,),
                ).fetchone()

            if not row:
                return None

            trends = _safe_json_loads(row["trends_json"], [])
            if not isinstance(trends, list):
                trends = []

            raw_top = _safe_json_loads(row["top_items_json"], [])
            if not isinstance(raw_top, list):
                raw_top = []

            stats = _safe_json_loads(row["stats_json"], {})
            if not isinstance(stats, dict):
                stats = {}

            cids = [
                str(entry.get("canonical_id"))
                for entry in raw_top
                if isinstance(entry, dict) and entry.get("canonical_id")
            ]

            item_map: dict[str, dict[str, Any]] = {}
            if cids:
                placeholders = ",".join("?" for _ in cids)
                item_rows = conn.execute(
                    f"{_ITEM_SELECT_SQL} WHERE c.canonical_id IN ({placeholders})",
                    cids,
                ).fetchall()
                for ir in item_rows:
                    item_map[ir["canonical_id"]] = _format_item_row(ir)

        hydrated_top: list[dict[str, Any]] = []
        for idx, entry in enumerate(raw_top, start=1):
            if not isinstance(entry, dict):
                continue
            cid = str(entry.get("canonical_id") or "")
            if not cid or cid not in item_map:
                continue
            hydrated_top.append(
                {
                    "rank": int(entry.get("rank") or idx),
                    "weekly_note": str(entry.get("weekly_note") or ""),
                    "item": item_map[cid],
                }
            )
        hydrated_top.sort(key=lambda x: x["rank"])

        normalized_stats = {
            "days_covered": int(stats.get("days_covered") or 0),
            "total_raw": int(stats.get("total_raw") or 0),
            "total_canonical": int(stats.get("total_canonical") or 0),
            "milestone_count": int(stats.get("milestone_count") if stats.get("milestone_count") is not None else len(hydrated_top)),
            "total_star_delta": int(stats.get("total_star_delta") or 0),
            "top_tags": stats.get("top_tags") if isinstance(stats.get("top_tags"), list) else [],
        }

        return {
            "week_key": row["week_key"],
            "week_start": row["week_start"],
            "week_end": row["week_end"],
            "headline": row["headline"],
            "executive_summary": row["executive_summary"],
            "trends": trends,
            "top_items": hydrated_top,
            "stats": normalized_stats,
            "llm_model_used": row["llm_model_used"],
            "est_cost_cny": round(float(row["est_cost_cny"] or 0.0), 4),
            "generated_at": row["generated_at"],
        }

    def list_weekly_keys(self) -> list[str]:
        """Return available weekly digest keys in descending order."""
        with self.db.read_conn() as conn:
            rows = conn.execute(
                """
                SELECT week_key FROM weekly_digests
                ORDER BY week_start DESC, week_key DESC
                LIMIT 52
                """
            ).fetchall()
            return [r["week_key"] for r in rows]

    def export_weekly_markdown(self, week_key: str = "latest") -> tuple[str, str]:
        """Export a weekly digest as (filename, UTF-8 markdown_content) with sanitized external URLs."""
        digest = self.get_weekly_digest(week_key)
        if not digest:
            safe_key = re.sub(r"[^A-Za-z0-9._-]", "", str(week_key or "")) or today_date_str()
            filename = f"ai-pulse-weekly-{safe_key}.md"
            md = "\n".join(
                [
                    f"# AI Pulse 每周 AI 简报 ({safe_key})",
                    "",
                    "> 暂无已生成的每周 AI 简报。请先在页面中点击生成周报或等待每周一自动刷新。",
                    "",
                ]
            )
            return filename, md

        safe_wk = re.sub(r"[^A-Za-z0-9._-]", "", str(digest["week_key"])) or today_date_str()
        filename = f"ai-pulse-weekly-{safe_wk}.md"
        st = digest["stats"]
        top_tags_str = " ".join(f"`#{t[0]} ({t[1]})`" for t in st.get("top_tags") or [] if isinstance(t, (list, tuple)) and len(t) >= 2)

        lines = [
            f"# {digest['headline']}",
            "",
            f"> **AI Pulse 每周 AI 简报** · `{digest['week_key']}` ({digest['week_start']} ~ {digest['week_end']}) · 生成模型：`{digest['llm_model_used']}`",
            "",
            "## 本周总览",
            "",
            digest["executive_summary"],
            "",
            f"- **覆盖天数**：`{st.get('days_covered', 0)}` 天 | **原始信号**：`{st.get('total_raw', 0)}` 条 | **去重实体**：`{st.get('total_canonical', 0)}` 条 | **本周里程碑**：`{st.get('milestone_count', 0)}` 项 | **累计 Star 增量**：`+{st.get('total_star_delta', 0)}`",
        ]
        if top_tags_str:
            lines.append(f"- **高频主题**：{top_tags_str}")
        lines.append("")

        trends = digest.get("trends") or []
        if trends:
            lines.append("## 本周核心趋势")
            lines.append("")
            for tr in trends:
                if not isinstance(tr, dict):
                    continue
                tag = str(tr.get("tag") or "").strip()
                title = str(tr.get("title") or "").strip()
                detail = str(tr.get("detail") or "").strip()
                tag_badge = f" `[#{tag}]`" if tag else ""
                lines.append(f"- **{title}**{tag_badge}：{detail}")
            lines.append("")

        top_items = digest.get("top_items") or []
        if top_items:
            lines.append(f"## 本周 Top {len(top_items)} 里程碑精选")
            lines.append("")
            for entry in top_items:
                rank = entry.get("rank", 1)
                note = str(entry.get("weekly_note") or "").strip()
                item = entry.get("item") or {}
                title_zh = item.get("title_zh") or item.get("primary_title") or "Untitled"
                lines.append(f"### #{rank}. {title_zh}")
                if item.get("primary_title") and item["primary_title"] != title_zh:
                    lines.append(f"- **原标题**：{item['primary_title']}")
                scores = item.get("scores") or {}
                lines.append(
                    f"- **赛道**：`{item.get('track', 'creative')}` | **综合分**：`{scores.get('final', 0.0)}` | **日期**：`{item.get('digest_date', '')}` | **多源共振**：`{item.get('resonance_count', 1)}`"
                )
                if note:
                    lines.append(f"- **本周里程碑评语**：{note}")
                if item.get("one_liner"):
                    lines.append(f"- **一句话看点**：{item['one_liner']}")
                if item.get("sub_tags"):
                    lines.append("- **标签**：" + " ".join(f"`#{t}`" for t in item["sub_tags"]))
                link_parts: list[str] = []
                for k, v in (item.get("links") or {}).items():
                    safe_v = sanitize_http_url(v)
                    if safe_v:
                        safe_label = str(k).upper().replace("[", "").replace("]", "")
                        link_parts.append(f"[{safe_label}]({_md_escape_url(safe_v)})")
                if link_parts:
                    lines.append("- **传送门**：" + " · ".join(link_parts))
                lines.append("")

        return filename, "\n".join(lines)

    # ------------------------------------------------------------------
    # Disk Hygiene: Orphan Thumbnail Cleanup
    # ------------------------------------------------------------------
    def cleanup_orphan_thumbnails(
        self,
        max_age_days: int = 30,
        *,
        thumbs_dir: Path | None = None,
    ) -> int:
        """Delete unreferenced files in THUMBS_DIR older than `max_age_days`.

        Files referenced by any row in `canonical_items.media_thumb_path` (including
        historical digests and bookmarked items) are ALWAYS preserved regardless of age.
        """
        target_dir = thumbs_dir or _cfg.THUMBS_DIR
        if not target_dir.exists() or not target_dir.is_dir():
            return 0

        with self.db.read_conn() as conn:
            rows = conn.execute(
                "SELECT DISTINCT media_thumb_path FROM canonical_items WHERE media_thumb_path IS NOT NULL"
            ).fetchall()

        referenced: set[str] = set()
        for row in rows:
            raw_val = str(row["media_thumb_path"] or "").strip()
            if raw_val:
                name = Path(raw_val).name
                if name:
                    referenced.add(name)

        cutoff_ts = time.time() - (max(0, int(max_age_days)) * 86400)
        removed = 0
        for entry in target_dir.iterdir():
            try:
                if not entry.is_file():
                    continue
                if entry.name in referenced:
                    continue
                if entry.stat().st_mtime < cutoff_ts:
                    entry.unlink(missing_ok=True)
                    removed += 1
            except OSError:
                continue
        return removed
