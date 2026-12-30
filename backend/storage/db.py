"""SQLite connection management, WAL + FTS5 initialization, and schema migrations."""

from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from backend.config import DB_PATH, ensure_runtime_dirs

_WRITE_LOCK = threading.RLock()

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS raw_items (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    source_type     TEXT NOT NULL,
    source_item_id  TEXT NOT NULL,
    url             TEXT NOT NULL,
    canonical_url   TEXT,
    title           TEXT NOT NULL,
    summary_raw     TEXT,
    author          TEXT,
    author_handle   TEXT,
    published_at    TEXT NOT NULL,
    fetched_at      TEXT NOT NULL,
    metrics_json    TEXT NOT NULL,
    extracted_keys  TEXT NOT NULL,
    canonical_id    TEXT,
    UNIQUE(source_type, source_item_id)
);

CREATE TABLE IF NOT EXISTS canonical_items (
    canonical_id            TEXT PRIMARY KEY,
    digest_date             TEXT NOT NULL,
    primary_title           TEXT NOT NULL,
    title_zh                TEXT,
    subtitle                TEXT,
    one_liner               TEXT,
    why_it_matters_json     TEXT,
    mechanism_note          TEXT,
    track                   TEXT NOT NULL,
    sub_tags_json           TEXT,
    repro_difficulty        INTEGER DEFAULT 3,
    repro_note              TEXT,
    read_time_min           INTEGER DEFAULT 3,
    links_json              TEXT NOT NULL,
    source_types_json       TEXT NOT NULL,
    resonance_count         INTEGER NOT NULL DEFAULT 1,
    resonance_timeline_json TEXT,
    stars                   INTEGER DEFAULT 0,
    star_delta_24h          INTEGER DEFAULT 0,
    sparkline_json          TEXT,
    art_seed                TEXT DEFAULT 'agent',
    score_velocity          REAL DEFAULT 0,
    score_pedigree          REAL DEFAULT 0,
    score_resonance         REAL DEFAULT 0,
    score_novelty           REAL DEFAULT 0,
    score_llm_algo          REAL DEFAULT 0,
    score_llm_creative      REAL DEFAULT 0,
    slop_penalty            REAL DEFAULT 0,
    score_stage1            REAL DEFAULT 0,
    score_final             REAL DEFAULT 0,
    is_selected             INTEGER DEFAULT 0,
    llm_model_used          TEXT,
    media_thumb_path        TEXT,
    merge_audit_json        TEXT,
    created_at              TEXT NOT NULL,
    updated_at              TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS repo_star_snapshots (
    repo_full_name  TEXT NOT NULL,
    snapshot_date   TEXT NOT NULL,
    stars           INTEGER NOT NULL,
    forks           INTEGER NOT NULL,
    open_issues     INTEGER NOT NULL,
    repo_created_at TEXT NOT NULL,
    primary_lang    TEXT,
    PRIMARY KEY (repo_full_name, snapshot_date)
);

CREATE TABLE IF NOT EXISTS user_actions (
    canonical_id    TEXT PRIMARY KEY REFERENCES canonical_items(canonical_id) ON DELETE CASCADE,
    is_read         INTEGER DEFAULT 0,
    is_bookmarked   INTEGER DEFAULT 0,
    repro_status    TEXT DEFAULT 'none',
    feedback        INTEGER DEFAULT 0,
    user_note       TEXT DEFAULT '',
    updated_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS source_runs (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id            TEXT NOT NULL,
    stage             TEXT NOT NULL,
    status            TEXT NOT NULL,
    items_count       INTEGER DEFAULT 0,
    duration_ms       INTEGER DEFAULT 0,
    prompt_tokens     INTEGER DEFAULT 0,
    completion_tokens INTEGER DEFAULT 0,
    est_cost_cny      REAL DEFAULT 0.0,
    error_message     TEXT,
    started_at        TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS weekly_digests (
    week_key          TEXT PRIMARY KEY,
    week_start        TEXT NOT NULL,
    week_end          TEXT NOT NULL,
    headline          TEXT NOT NULL,
    executive_summary TEXT NOT NULL,
    trends_json       TEXT NOT NULL,
    top_items_json    TEXT NOT NULL,
    stats_json        TEXT NOT NULL,
    llm_model_used    TEXT NOT NULL,
    est_cost_cny      REAL DEFAULT 0.0,
    generated_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS item_deep_dives (
    canonical_id TEXT NOT NULL,
    lang TEXT NOT NULL DEFAULT 'zh',
    content_json TEXT NOT NULL,
    model_used TEXT DEFAULT '',
    est_cost_cny REAL DEFAULT 0.0,
    generated_at TEXT NOT NULL,
    PRIMARY KEY (canonical_id, lang)
);

CREATE VIRTUAL TABLE IF NOT EXISTS canonical_items_fts USING fts5(
    canonical_id UNINDEXED,
    primary_title,
    title_zh,
    one_liner,
    sub_tags_text,
    user_note,
    tokenize='unicode61'
);

CREATE INDEX IF NOT EXISTS idx_raw_canonical ON raw_items(canonical_id);
CREATE INDEX IF NOT EXISTS idx_raw_source_fetched ON raw_items(source_type, fetched_at DESC);
CREATE INDEX IF NOT EXISTS idx_canon_date_selected ON canonical_items(digest_date, is_selected, score_final DESC);
CREATE INDEX IF NOT EXISTS idx_snapshot_date ON repo_star_snapshots(snapshot_date);
CREATE INDEX IF NOT EXISTS idx_source_runs_stage ON source_runs(stage, started_at DESC);
CREATE INDEX IF NOT EXISTS idx_weekly_digests_start ON weekly_digests(week_start DESC);
"""

# Forward-compatible column migrations if an older DB file already exists
_CANONICAL_EXTRA_COLUMNS = [
    ("subtitle", "TEXT"),
    ("mechanism_note", "TEXT"),
    ("resonance_timeline_json", "TEXT"),
    ("stars", "INTEGER DEFAULT 0"),
    ("star_delta_24h", "INTEGER DEFAULT 0"),
    ("sparkline_json", "TEXT"),
    ("art_seed", "TEXT DEFAULT 'agent'"),
    ("score_novelty", "REAL DEFAULT 0"),
]


class Database:
    """Thread-safe SQLite WAL database wrapper."""

    def __init__(self, db_path: Path | str | None = None) -> None:
        ensure_runtime_dirs()
        self.db_path = Path(db_path) if db_path is not None else DB_PATH
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(
            str(self.db_path),
            timeout=10.0,
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute("PRAGMA busy_timeout=5000;")
        return conn

    @contextmanager
    def read_conn(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def write_conn(self) -> Iterator[sqlite3.Connection]:
        with _WRITE_LOCK:
            conn = self._connect()
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def init_db(self) -> None:
        with self.write_conn() as conn:
            conn.executescript(SCHEMA_SQL)
            existing = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(canonical_items)").fetchall()
            }
            for col_name, col_def in _CANONICAL_EXTRA_COLUMNS:
                if col_name not in existing:
                    conn.execute(f"ALTER TABLE canonical_items ADD COLUMN {col_name} {col_def}")

    init_schema = init_db


_default_db: Database | None = None


def get_db() -> Database:
    global _default_db
    if _default_db is None:
        _default_db = Database()
    return _default_db
