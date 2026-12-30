"""Shared pytest fixtures with strict filesystem, SQLite, settings, and env isolation.

Every test runs against temporary paths under pytest's `tmp_path` so the user's live
D:\\AI-Pulse\\data\\ai_pulse.db, data\\thumbs\\, data\\.pipeline.lock, and
config\\settings.yaml are NEVER read for real secrets or modified.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any, Callable

import pytest
import yaml
from fastapi.testclient import TestClient

# Ensure repo root is on sys.path
REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import backend.config as cfg_mod
import backend.ingest.base as ingest_base_mod
import backend.pipeline.runner as runner_mod
import backend.storage.db as db_mod
from backend.config import AppSettings
from backend.ingest.base import RawItem
from backend.pipeline.canonicalizer import CanonicalEntity
from backend.storage.db import Database
from backend.storage.repository import Repository

_SENSITIVE_ENV_VARS = (
    "GEMINI_API_KEY",
    "OPENAI_API_KEY",
    "GITHUB_TOKEN",
    "X_API_KEY",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
)


@pytest.fixture(autouse=True)
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    """Autouse fixture isolating DB, thumbs, settings, lockfile, and env vars for EVERY test."""
    data_dir = tmp_path / "data"
    thumbs_dir = data_dir / "thumbs"
    logs_dir = data_dir / "logs"
    exports_dir = data_dir / "exports"
    edge_dir = data_dir / "edge"
    config_dir = tmp_path / "config"

    for d in (data_dir, thumbs_dir, logs_dir, exports_dir, edge_dir, config_dir):
        d.mkdir(parents=True, exist_ok=True)

    db_path = data_dir / "ai_pulse.db"
    lock_path = data_dir / ".pipeline.lock"
    settings_path = config_dir / "settings.yaml"
    settings_example_path = config_dir / "settings.example.yaml"

    # Write clean, secret-free default settings into isolated tmp config
    default_settings = AppSettings().model_dump()
    settings_path.write_text(
        yaml.safe_dump(default_settings, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    settings_example_path.write_text(
        yaml.safe_dump(default_settings, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )

    # Clear real secrets and proxy env vars
    for var in _SENSITIVE_ENV_VARS:
        monkeypatch.delenv(var, raising=False)

    # Patch backend.config paths (keep WATCHLIST_PATH, TIER1_LABS_PATH, FEEDS_PATH read-only)
    monkeypatch.setattr(cfg_mod, "DATA_DIR", data_dir)
    monkeypatch.setattr(cfg_mod, "THUMBS_DIR", thumbs_dir)
    monkeypatch.setattr(cfg_mod, "LOGS_DIR", logs_dir)
    monkeypatch.setattr(cfg_mod, "EXPORTS_DIR", exports_dir)
    monkeypatch.setattr(cfg_mod, "EDGE_PROFILE_DIR", edge_dir)
    monkeypatch.setattr(cfg_mod, "CONFIG_DIR", config_dir)
    monkeypatch.setattr(cfg_mod, "DB_PATH", db_path)
    monkeypatch.setattr(cfg_mod, "LOCK_FILE_PATH", lock_path)
    monkeypatch.setattr(cfg_mod, "SETTINGS_PATH", settings_path)
    monkeypatch.setattr(cfg_mod, "SETTINGS_EXAMPLE_PATH", settings_example_path)

    # Patch module-level imported bindings across backend
    monkeypatch.setattr(db_mod, "DB_PATH", db_path)
    monkeypatch.setattr(ingest_base_mod, "THUMBS_DIR", thumbs_dir)
    monkeypatch.setattr(runner_mod, "LOCK_FILE_PATH", lock_path)
    # ProcessFileLock.__init__ binds lock_path=LOCK_FILE_PATH as a default arg at import time
    orig_lock_defaults = runner_mod.ProcessFileLock.__init__.__defaults__
    runner_mod.ProcessFileLock.__init__.__defaults__ = (lock_path,)

    # Patch backend.main if already imported; otherwise importing it inside the test will see patched values
    if "backend.main" in sys.modules:
        monkeypatch.setattr(sys.modules["backend.main"], "THUMBS_DIR", thumbs_dir)

    # Reset DB singleton before test
    monkeypatch.setattr(db_mod, "_default_db", None)
    if hasattr(db_mod, "_db_instance"):
        monkeypatch.setattr(db_mod, "_db_instance", None)

    # Reset in-memory sync tracker
    fresh_tracker = runner_mod.SyncProgressTracker()
    monkeypatch.setattr(runner_mod, "sync_tracker", fresh_tracker)
    if "backend.api.routes_system" in sys.modules:
        monkeypatch.setattr(sys.modules["backend.api.routes_system"], "sync_tracker", fresh_tracker)
        monkeypatch.setattr(sys.modules["backend.api.routes_system"], "_active_sync_task", None)

    yield {
        "tmp_path": tmp_path,
        "data_dir": data_dir,
        "thumbs_dir": thumbs_dir,
        "db_path": db_path,
        "lock_path": lock_path,
        "config_dir": config_dir,
        "settings_path": settings_path,
    }

    # Restore defaults & clear DB singleton after test
    runner_mod.ProcessFileLock.__init__.__defaults__ = orig_lock_defaults
    db_mod._default_db = None


@pytest.fixture()
def db(isolated_env: dict[str, Path]) -> Database:
    """Isolated SQLite WAL + FTS5 Database instance."""
    database = Database(isolated_env["db_path"])
    db_mod._default_db = database
    return database


@pytest.fixture()
def repo(db: Database) -> Repository:
    """Isolated Repository instance backed by the temporary SQLite DB."""
    return Repository(db)


@pytest.fixture()
def write_settings(isolated_env: dict[str, Path]) -> Callable[..., AppSettings]:
    """Helper fixture to persist custom AppSettings into the isolated settings.yaml."""

    def _writer(**kwargs: Any) -> AppSettings:
        settings = AppSettings(**kwargs)
        isolated_env["settings_path"].write_text(
            yaml.safe_dump(settings.model_dump(), allow_unicode=True, sort_keys=False),
            encoding="utf-8",
        )
        return settings

    return _writer


@pytest.fixture()
def client(isolated_env: dict[str, Path], db: Database, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    """FastAPI TestClient fully bound to isolated DB, thumbs dir, and settings."""
    import backend.main as main_mod

    monkeypatch.setattr(main_mod, "THUMBS_DIR", isolated_env["thumbs_dir"])
    app = main_mod.create_app()
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture()
def make_raw_item() -> Callable[..., RawItem]:
    """Factory for realistic RawItem instances."""

    def _factory(**overrides: Any) -> RawItem:
        defaults: dict[str, Any] = {
            "source_type": "github",
            "source_item_id": "indie-lab/pulse-demo",
            "url": "https://github.com/indie-lab/pulse-demo",
            "canonical_url": "https://github.com/indie-lab/pulse-demo",
            "title": "PulseDemo: Real-time WebGPU AI Shader Sandbox",
            "summary_raw": "Interactive WebGPU shader synthesis sandbox built for local testing.",
            "author": "indie-lab",
            "author_handle": "indie-lab",
            "published_at": "2026-12-29T06:00:00+00:00",
            "fetched_at": "2026-12-29T07:00:00+00:00",
            "metrics": {"stars": 320, "star_delta_24h": 140, "age_days": 2.0},
            "extracted_urls": [],
            "extracted_keys": [],
        }
        defaults.update(overrides)
        return RawItem(**defaults)

    return _factory


@pytest.fixture()
def make_canonical_entity(make_raw_item: Callable[..., RawItem]) -> Callable[..., CanonicalEntity]:
    """Factory for realistic CanonicalEntity instances."""

    def _factory(**overrides: Any) -> CanonicalEntity:
        raw_items = overrides.pop("raw_items", None)
        if raw_items is None:
            raw_items = [make_raw_item()]
        defaults: dict[str, Any] = {
            "canonical_id": "github_indie-lab_pulse-demo",
            "primary_title": "PulseDemo: Real-time WebGPU AI Shader Sandbox",
            "subtitle": "indie-lab/pulse-demo",
            "summary_combined": "[GitHub] Interactive WebGPU shader synthesis sandbox.",
            "links": {"github": "https://github.com/indie-lab/pulse-demo"},
            "source_types": ["github"],
            "resonance_count": 1,
            "resonance_timeline": [
                {"time": "06:00", "source": "github", "label": "GitHub", "detail": "24h +140 ★"}
            ],
            "raw_items": raw_items,
            "keys": ["github:indie-lab/pulse-demo"],
            "merge_audit": {"raw_source_ids": ["github:indie-lab/pulse-demo"], "merge_edges": []},
            "stars": 320,
            "star_delta_24h": 140,
            "sparkline": [80, 120, 180, 320],
            "score_velocity": 72.0,
            "score_pedigree": 50.0,
            "score_resonance": 20.0,
            "score_stage1": 58.0,
            "track": "creative",
            "sub_tags": ["WebGPU/Shader", "开源生态"],
            "score_final": 78.0,
        }
        defaults.update(overrides)
        return CanonicalEntity(**defaults)

    return _factory


@pytest.fixture()
def seed_canonical_item(repo: Repository) -> Callable[..., dict[str, Any]]:
    """Helper fixture to insert a canonical item directly into the isolated SQLite DB."""

    def _seed(digest_date: str = "2026-12-29", **overrides: Any) -> dict[str, Any]:
        item: dict[str, Any] = {
            "canonical_id": "github_demo_item_1",
            "primary_title": "FlashKV-Sparse: Sublinear KV-Cache CUDA Kernel",
            "title_zh": "FlashKV-Sparse：长上下文显存直降 78% 的稀疏注意力内核",
            "subtitle": "fast-lab/flashkv-sparse · arXiv:2612.11111",
            "one_liner": "通过 Triton/CUDA 稀疏注意力内核将长文本推理显存压缩 78%。",
            "why_it_matters": [
                "提出亚线性 KV Cache 稀疏压缩算法",
                "开源可复现 Triton 内核与基准脚本",
                "单卡 24GB 即可推理 128K 上下文",
            ],
            "mechanism_note": "采用动态块级注意力路由与 FP8 KV 量化。",
            "track": "algorithmic",
            "sub_tags": ["推理加速", "CUDA内核"],
            "repro_difficulty": 2,
            "repro_note": "单卡消费级 GPU 可直接运行基准测试",
            "read_time_min": 4,
            "links": {
                "github": "https://github.com/fast-lab/flashkv-sparse",
                "arxiv": "https://arxiv.org/abs/2612.11111",
            },
            "source_types": ["github", "arxiv"],
            "resonance_count": 2,
            "resonance_timeline": [
                {"time": "06:00", "source": "arxiv", "label": "arXiv", "detail": "论文发布"},
                {"time": "07:00", "source": "github", "label": "GitHub", "detail": "+310 ★"},
            ],
            "stars": 950,
            "star_delta_24h": 310,
            "sparkline": [200, 410, 640, 950],
            "art_seed": "kernel",
            "score_velocity": 86.0,
            "score_pedigree": 84.0,
            "score_resonance": 68.0,
            "score_novelty": 91.0,
            "score_llm_algo": 91.0,
            "score_llm_creative": 68.0,
            "slop_penalty": 0.0,
            "score_stage1": 81.2,
            "score_final": 84.8,
            "is_selected": True,
            "llm_model_used": "gemini-3-flash-preview",
            "merge_audit": {
                "raw_source_ids": ["github:fast-lab/flashkv-sparse", "arxiv:2612.11111"],
                "merge_edges": [],
            },
        }
        item.update(overrides)
        repo.save_canonical_items(digest_date, [item], reset_selection_for_date=False)
        return item

    return _seed
