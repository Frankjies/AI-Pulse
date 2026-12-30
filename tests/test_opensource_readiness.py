"""Open-source release readiness tests: portability, dynamic port, disk hygiene, logging, scripts & CI."""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
import os
import re
import socket
import time
from pathlib import Path
from typing import Any, Callable

import pytest
import yaml
from fastapi.testclient import TestClient

import backend.config as cfg_mod
import backend.main as main_mod
from backend.config import (
    AppSettings,
    bootstrap_user_configs,
    clear_active_port,
    ensure_runtime_dirs,
    read_active_port,
    resolve_runtime_paths,
    write_active_port,
)
from backend.desktop import notifier as notifier_mod
from backend.storage.repository import Repository

REPO_ROOT = Path(__file__).resolve().parent.parent


# ==============================================================================
# 1. Dynamic Free Port & Active Port Sync
# ==============================================================================


def test_find_free_port_returns_preferred_when_free() -> None:
    """find_free_port should return the preferred port when it is available."""
    # Reserve an ephemeral port briefly just to learn a free port number, then release it
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        candidate = probe.getsockname()[1]

    chosen = main_mod.find_free_port(preferred=candidate, host="127.0.0.1")
    assert chosen == candidate


def test_find_free_port_falls_back_when_preferred_is_busy() -> None:
    """find_free_port must fall back cleanly to an ephemeral free port when preferred is occupied."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as busy_sock:
        busy_sock.bind(("127.0.0.1", 0))
        busy_sock.listen(1)
        busy_port = busy_sock.getsockname()[1]

        fallback_port = main_mod.find_free_port(preferred=busy_port, host="127.0.0.1")
        assert fallback_port != busy_port
        assert 1024 <= fallback_port <= 65535

        # Verify the returned fallback port is genuinely bindable
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as verify_sock:
            verify_sock.bind(("127.0.0.1", fallback_port))


def test_active_port_persistence_and_notifier_sync(isolated_env: dict[str, Path]) -> None:
    """DATA_DIR/.active_port persists the active port and notifier reads it dynamically."""
    # Default fallback when .active_port does not exist
    assert read_active_port(default=8765) == 8765
    assert notifier_mod.get_active_app_url() == "http://127.0.0.1:8765"

    # Persist a dynamic port and verify read_active_port + notifier pick it up
    port_file = write_active_port(51923)
    assert port_file == isolated_env["data_dir"] / ".active_port"
    assert port_file.exists()
    assert read_active_port(default=8765) == 51923
    assert notifier_mod.get_active_app_url() == "http://127.0.0.1:51923"

    # clear_active_port respects expected_port guard
    clear_active_port(expected_port=9999)
    assert read_active_port(default=8765) == 51923
    clear_active_port(expected_port=51923)
    assert not port_file.exists()
    assert read_active_port(default=8765) == 8765


def test_create_app_allows_dynamic_active_port_cors_and_csrf(
    isolated_env: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """create_app(active_port=...) dynamically allows that port in CORS & CSRF while blocking evil origins."""
    monkeypatch.setattr(main_mod, "THUMBS_DIR", isolated_env["thumbs_dir"])
    dyn_port = 52431
    app = main_mod.create_app(active_port=dyn_port)

    with TestClient(app) as client:
        # Dynamic port origin allowed for mutating API call + CORS preflight
        ok_resp = client.post(
            "/api/system/settings",
            json={"daily_limit": 18},
            headers={"Origin": f"http://127.0.0.1:{dyn_port}"},
        )
        assert ok_resp.status_code == 200
        assert ok_resp.headers.get("access-control-allow-origin") == f"http://127.0.0.1:{dyn_port}"

        # Foreign origin still blocked
        evil_resp = client.post(
            "/api/system/settings",
            json={"daily_limit": 18},
            headers={"Origin": "https://evil.example.com"},
        )
        assert evil_resp.status_code == 403


# ==============================================================================
# 2. Lazy Edge Profile Dir & Config Bootstrap
# ==============================================================================


def test_ensure_runtime_dirs_does_not_create_edge_dir(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ensure_runtime_dirs() must create data/thumbs/logs/exports but NEVER data/edge/."""
    fresh_data = tmp_path / "fresh_data"
    fresh_thumbs = fresh_data / "thumbs"
    fresh_logs = fresh_data / "logs"
    fresh_exports = fresh_data / "exports"
    fresh_edge = fresh_data / "edge"
    fresh_config = tmp_path / "fresh_config"

    monkeypatch.setattr(cfg_mod, "DATA_DIR", fresh_data)
    monkeypatch.setattr(cfg_mod, "THUMBS_DIR", fresh_thumbs)
    monkeypatch.setattr(cfg_mod, "LOGS_DIR", fresh_logs)
    monkeypatch.setattr(cfg_mod, "EXPORTS_DIR", fresh_exports)
    monkeypatch.setattr(cfg_mod, "EDGE_PROFILE_DIR", fresh_edge)
    monkeypatch.setattr(cfg_mod, "CONFIG_DIR", fresh_config)
    monkeypatch.setattr(cfg_mod, "BUNDLE_DIR", REPO_ROOT)

    ensure_runtime_dirs()

    assert fresh_data.is_dir()
    assert fresh_thumbs.is_dir()
    assert fresh_logs.is_dir()
    assert fresh_exports.is_dir()
    assert not fresh_edge.exists(), "data/edge/ must be created lazily only when launch_edge_app() runs!"

    # Verify bootstrap_user_configs() copied missing templates cleanly
    for fname in ("watchlist.yaml", "tier1_labs.yaml", "feeds.yaml", "settings.example.yaml"):
        assert (fresh_config / fname).is_file(), f"Missing bootstrapped config template: {fname}"


def test_bootstrap_user_configs_never_overwrites_existing_files(tmp_path: Path) -> None:
    """bootstrap_user_configs() must never clobber user-customized YAML files."""
    bundle_dir = tmp_path / "bundle"
    (bundle_dir / "config").mkdir(parents=True)
    for fname in ("watchlist.yaml", "tier1_labs.yaml", "feeds.yaml", "settings.example.yaml"):
        (bundle_dir / "config" / fname).write_text(f"# bundled {fname}\n", encoding="utf-8")

    user_config = tmp_path / "user_config"
    user_config.mkdir(parents=True)
    custom_watchlist = "# user custom watchlist\nrepos: [my/repo]\n"
    (user_config / "watchlist.yaml").write_text(custom_watchlist, encoding="utf-8")

    copied = bootstrap_user_configs(config_dir=user_config, bundle_dir=bundle_dir, base_dir=bundle_dir)
    assert "watchlist.yaml" not in copied
    assert set(copied) == {"tier1_labs.yaml", "feeds.yaml", "settings.example.yaml"}
    assert (user_config / "watchlist.yaml").read_text(encoding="utf-8") == custom_watchlist


# ==============================================================================
# 3. RotatingFileHandler & Orphan Thumbnail Hygiene
# ==============================================================================


def test_desktop_logging_uses_rotating_file_handler() -> None:
    """Desktop log handler must use RotatingFileHandler (5MB x 3 backups) with secret redaction."""
    rotating_handlers = [h for h in main_mod._log_handlers if isinstance(h, RotatingFileHandler)]
    assert len(rotating_handlers) == 1, "Expected exactly one RotatingFileHandler in backend.main._log_handlers"
    handler = rotating_handlers[0]
    assert handler.maxBytes == 5 * 1024 * 1024
    assert handler.backupCount == 3
    assert any(isinstance(f, main_mod._SecretRedactingFilter) for f in handler.filters)


def test_cleanup_orphan_thumbnails_preserves_referenced_and_recent_deletes_old_orphans(
    isolated_env: dict[str, Path],
    repo: Repository,
    seed_canonical_item: Callable[..., dict[str, Any]],
) -> None:
    """cleanup_orphan_thumbnails(30) deletes ONLY >30d unreferenced files, keeping referenced & recent files."""
    thumbs_dir = isolated_env["thumbs_dir"]

    ref_old = thumbs_dir / "referenced_old.png"
    orphan_old = thumbs_dir / "orphan_old.png"
    orphan_old_2 = thumbs_dir / "orphan_old_2.jpg"
    orphan_recent = thumbs_dir / "orphan_recent.png"

    for f in (ref_old, orphan_old, orphan_old_2, orphan_recent):
        f.write_bytes(b"\x89PNG\r\n\x1a\n" + b"X" * 2048)

    # Seed a canonical item referencing referenced_old.png
    seed_canonical_item(
        canonical_id="thumb_keep_item",
        media_thumb_path="referenced_old.png",
    )

    now = time.time()
    old_mtime = now - (45 * 86400)     # 45 days old (> 30 days)
    recent_mtime = now - (5 * 86400)   # 5 days old (< 30 days)

    os.utime(ref_old, (old_mtime, old_mtime))
    os.utime(orphan_old, (old_mtime, old_mtime))
    os.utime(orphan_old_2, (old_mtime, old_mtime))
    os.utime(orphan_recent, (recent_mtime, recent_mtime))

    removed = repo.cleanup_orphan_thumbnails(max_age_days=30)

    assert removed == 2
    assert ref_old.exists(), "Referenced thumbnail must NEVER be deleted even if >30 days old"
    assert orphan_recent.exists(), "Recent (<30d) thumbnail must NOT be deleted"
    assert not orphan_old.exists(), "Old (>30d) unreferenced thumbnail must be deleted"
    assert not orphan_old_2.exists(), "Old (>30d) unreferenced thumbnail must be deleted"


# ==============================================================================
# 4. Portable Scripts, Example Config, Icon & CI Workflows
# ==============================================================================


@pytest.mark.parametrize(
    "script_rel",
    [
        "scripts/start_ai_pulse.bat",
        "scripts/register_task.ps1",
    ],
)
def test_launcher_scripts_have_zero_hardcoded_local_paths(script_rel: str) -> None:
    """Portable scripts must contain ZERO hardcoded D:\\AI-Pulse paths."""
    script_path = REPO_ROOT / script_rel
    assert script_path.is_file(), f"Missing script: {script_path}"
    content = script_path.read_text(encoding="utf-8")
    assert not re.search(r"d:\\ai-pulse", content, re.IGNORECASE), (
        f"Hardcoded D:\\AI-Pulse path found in {script_rel}!"
    )
    assert not re.search(r"d:/ai-pulse", content, re.IGNORECASE), (
        f"Hardcoded D:/AI-Pulse path found in {script_rel}!"
    )


def test_settings_example_yaml_loads_cleanly_with_zero_secrets() -> None:
    """config/settings.example.yaml must load cleanly into AppSettings with zero real secrets."""
    example_path = REPO_ROOT / "config" / "settings.example.yaml"
    assert example_path.is_file()
    raw = yaml.safe_load(example_path.read_text(encoding="utf-8"))
    assert isinstance(raw, dict)

    # All AppSettings fields should be represented in settings.example.yaml
    expected_fields = set(AppSettings.model_fields.keys())
    assert expected_fields.issubset(set(raw.keys())), (
        f"Missing fields in settings.example.yaml: {expected_fields - set(raw.keys())}"
    )

    loaded = AppSettings(**raw)
    assert loaded.llm_provider == "gemini"
    assert loaded.gemini_model == "gemini-3-flash-preview"
    assert loaded.llm_candidate_pool == 120
    assert loaded.gemini_api_key == ""
    assert loaded.openai_api_key == ""
    assert loaded.github_token == ""
    assert loaded.x_api_key == ""


def test_frozen_portable_vs_installed_vs_dev_path_resolution(tmp_path: Path) -> None:
    """resolve_runtime_paths() must cleanly resolve Dev, Frozen Portable, and Frozen Installed modes."""
    # 1. Source / Dev mode
    dev_src = tmp_path / "repo" / "backend" / "config.py"
    dev_paths = resolve_runtime_paths(frozen=False, source_file=dev_src, env={})
    assert dev_paths["mode"] == "dev"
    assert dev_paths["base_dir"] == (tmp_path / "repo").resolve()
    assert dev_paths["bundle_dir"] == (tmp_path / "repo").resolve()
    assert dev_paths["config_dir"] == (tmp_path / "repo" / "config").resolve()
    assert dev_paths["data_dir"] == (tmp_path / "repo" / "data").resolve()
    assert dev_paths["static_dir"] == (tmp_path / "repo" / "backend" / "static").resolve()

    # 2. Frozen Portable mode via .portable marker + external hot-editable static/index.html
    portable_dir = tmp_path / "portable_app"
    meipass_dir = portable_dir / "_internal"
    (portable_dir / "static").mkdir(parents=True)
    (portable_dir / "static" / "index.html").write_text("<html>hot UI</html>", encoding="utf-8")
    (portable_dir / ".portable").write_text("portable", encoding="utf-8")
    exe_path = portable_dir / "AI-Pulse.exe"

    port_paths = resolve_runtime_paths(
        frozen=True,
        executable=exe_path,
        meipass=meipass_dir,
        env={"LOCALAPPDATA": str(tmp_path / "LocalAppData")},
    )
    assert port_paths["mode"] == "portable"
    assert port_paths["bundle_dir"] == meipass_dir.resolve()
    assert port_paths["config_dir"] == (portable_dir / "config").resolve()
    assert port_paths["data_dir"] == (portable_dir / "data").resolve()
    assert port_paths["static_dir"] == (portable_dir / "static").resolve()

    # 3. Frozen Portable mode via AI_PULSE_PORTABLE=1 env var (without external static -> bundled fallback)
    env_portable_dir = tmp_path / "env_portable_app"
    env_meipass = env_portable_dir / "_internal"
    env_portable_dir.mkdir(parents=True)
    env_port_paths = resolve_runtime_paths(
        frozen=True,
        executable=env_portable_dir / "AI-Pulse.exe",
        meipass=env_meipass,
        env={"AI_PULSE_PORTABLE": "1", "LOCALAPPDATA": str(tmp_path / "LocalAppData")},
    )
    assert env_port_paths["mode"] == "portable"
    assert env_port_paths["config_dir"] == (env_portable_dir / "config").resolve()
    assert env_port_paths["data_dir"] == (env_portable_dir / "data").resolve()
    assert env_port_paths["static_dir"] == (env_meipass / "backend" / "static").resolve()

    # 4. Frozen Installed mode (no .portable marker, no AI_PULSE_PORTABLE)
    installed_dir = tmp_path / "program_files_app"
    inst_meipass = installed_dir / "_internal"
    installed_dir.mkdir(parents=True)
    local_app_data = tmp_path / "Users" / "Alice" / "AppData" / "Local"
    inst_paths = resolve_runtime_paths(
        frozen=True,
        executable=installed_dir / "AI-Pulse.exe",
        meipass=inst_meipass,
        env={"LOCALAPPDATA": str(local_app_data)},
    )
    assert inst_paths["mode"] == "installed"
    assert inst_paths["bundle_dir"] == inst_meipass.resolve()
    assert inst_paths["config_dir"] == (local_app_data / "AI-Pulse" / "config")
    assert inst_paths["data_dir"] == (local_app_data / "AI-Pulse" / "data")
    assert inst_paths["static_dir"] == (inst_meipass / "backend" / "static").resolve()


def test_icon_and_github_workflows_exist_and_parse_cleanly() -> None:
    """assets/ai_pulse.ico and GitHub Actions workflow YAMLs must exist and parse cleanly."""
    from PIL import Image

    ico_path = REPO_ROOT / "assets" / "ai_pulse.ico"
    assert ico_path.is_file() and ico_path.stat().st_size > 1024
    with Image.open(ico_path) as img:
        assert img.format == "ICO"
        assert img.size[0] >= 16 and img.size[1] >= 16

    for wf in (".github/workflows/ci.yml", ".github/workflows/release.yml"):
        wf_path = REPO_ROOT / wf
        assert wf_path.is_file(), f"Missing workflow file: {wf}"
        parsed = yaml.safe_load(wf_path.read_text(encoding="utf-8"))
        assert isinstance(parsed, dict) and "jobs" in parsed
