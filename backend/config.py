"""Centralized configuration, path resolution, and YAML loaders for AI Pulse."""

from __future__ import annotations

import logging
import os
import re
import shutil
import sys
import threading
from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

import yaml
from pydantic import BaseModel, Field, ValidationError, field_validator

from backend.security.dpapi import is_dpapi_supported, protect_secret, unprotect_secret

logger = logging.getLogger("ai_pulse.config")

APP_VERSION = "0.2.2"

_SETTINGS_LOCK = threading.RLock()

SECRET_SETTING_KEYS: tuple[str, ...] = (
    "gemini_api_key",
    "openai_api_key",
    "github_token",
    "x_api_key",
)

GEMINI_MODEL_RE = re.compile(r"^[A-Za-z0-9._-]{1,80}$")
GITHUB_REPO_SLUG_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
VALID_SOURCE_TRACKS: tuple[str, ...] = ("algorithmic", "creative", "hybrid")

_REDACT_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"([?&]key=)[^&\s\"'<>]+", re.IGNORECASE), r"\1***REDACTED***"),
    (re.compile(r"(x-goog-api-key['\"]?\s*[:=]\s*['\"]?)[^\s\"',;<>]+", re.IGNORECASE), r"\1***REDACTED***"),
    (re.compile(r"(Bearer\s+)[A-Za-z0-9._\-+/=]{6,}", re.IGNORECASE), r"\1***REDACTED***"),
    (re.compile(r"dpapi:v1:[A-Za-z0-9+/=]{12,}"), "dpapi:v1:***REDACTED***"),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{10,}\b"), "***REDACTED***"),
    (re.compile(r"\bAQ\.A[0-9A-Za-z._-]{8,}"), "***REDACTED***"),
    (re.compile(r"\bsk-[A-Za-z0-9._-]{10,}"), "***REDACTED***"),
    (re.compile(r"\bghp_[A-Za-z0-9_]{10,}"), "***REDACTED***"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{10,}"), "***REDACTED***"),
]

_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")


def redact_secrets(text: Any) -> str:
    """Redact API keys, Bearer tokens, and ?key= query params from logs and error messages."""
    s = "" if text is None else str(text)
    if not s:
        return ""
    for pat, repl in _REDACT_PATTERNS:
        s = pat.sub(repl, s)
    return s


def sanitize_http_url(url: Any) -> str:
    """Allow ONLY http:// and https:// URLs with a valid netloc; return '' for unsafe schemes."""
    if not url or not isinstance(url, str):
        return ""
    cleaned = _CONTROL_CHARS_RE.sub("", url).strip()
    if not cleaned:
        return ""
    try:
        parsed = urlparse(cleaned)
        if parsed.scheme.lower() not in ("http", "https"):
            return ""
        if not parsed.netloc or not parsed.hostname:
            return ""
        return cleaned
    except Exception:
        return ""


def sanitize_links_dict(links: Any) -> dict[str, str]:
    """Return a copy of a links mapping containing ONLY safe http:// or https:// URLs."""
    if not isinstance(links, dict):
        return {}
    out: dict[str, str] = {}
    for k, v in links.items():
        safe = sanitize_http_url(v)
        if safe:
            out[str(k)] = safe
    return out


def is_loopback_url(url: str) -> bool:
    """Return True when url's parsed hostname is loopback (127.0.0.1, localhost, or ::1)."""
    v = (url or "").strip()
    if not v:
        return False
    try:
        parsed = urlparse(v)
        host = (parsed.hostname or "").strip().lower()
        return host in ("127.0.0.1", "localhost", "::1")
    except Exception:
        return False


def validate_llm_base_url(value: str) -> str:
    """Require https:// or local http://127.0.0.1 / http://localhost / http://[::1] for LLM API base URLs."""
    v = (value or "").strip()
    if not v:
        return ""
    parsed = urlparse(v)
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").lower()
    if not host:
        raise ValueError("Base URL must include a valid hostname")
    if scheme == "https":
        return v
    if scheme == "http" and host in ("127.0.0.1", "localhost", "::1"):
        return v
    raise ValueError("Base URL must use https:// (or http://127.0.0.1 / http://localhost for local models)")


def validate_gemini_model_name(value: str) -> str:
    """Validate Gemini model identifier against strict allowlist regex (blocks path injection)."""
    v = (value or "").strip()
    if not GEMINI_MODEL_RE.match(v):
        raise ValueError("gemini_model must match ^[A-Za-z0-9._-]{1,80}$")
    return v


def validate_github_repo_slug(value: str) -> str:
    """Validate GitHub repository slug in strict owner/repo format."""
    v = (value or "").strip()
    if not GITHUB_REPO_SLUG_RE.match(v):
        raise ValueError("GitHub repo must match ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
    owner, repo = v.split("/", 1)
    if owner in (".", "..") or repo in (".", "..") or ".." in v:
        raise ValueError("GitHub repo slug contains invalid path segments")
    return v


def validate_custom_rss_url(value: str) -> str:
    """Validate an RSS/Atom feed URL with strict HTTP(S) and public-host SSRF guards."""
    from backend.ingest.base import is_safe_public_url

    safe = sanitize_http_url(value)
    if not safe or not is_safe_public_url(safe):
        raise ValueError(f"Unsafe or invalid RSS feed URL: {value!r}")
    return safe


def validate_focus_topics_list(topics: list[Any]) -> list[str]:
    """Validate and deduplicate a list of user focus topics (non-empty strings <= 60 chars, max 50)."""
    if not isinstance(topics, list):
        raise ValueError("focus_topics must be a list of strings")
    if len(topics) > 50:
        raise ValueError("focus_topics cannot exceed 50 entries")
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw_item in topics:
        if not isinstance(raw_item, str):
            raise ValueError("Each focus topic must be a string")
        t = _CONTROL_CHARS_RE.sub("", raw_item).strip()
        if not t:
            raise ValueError("Focus topics must be non-empty strings")
        if len(t) > 60:
            raise ValueError("Each focus topic must be <= 60 characters")
        key = t.lower()
        if key not in seen:
            seen.add(key)
            cleaned.append(t)
    return cleaned


def parse_focus_topics(raw: str | list[str] | None) -> list[str]:
    """Parse user_focus_topics string (or list) into a clean deduplicated list of topics."""
    if not raw:
        return []
    if isinstance(raw, list):
        parts = [str(item) for item in raw]
    else:
        parts = re.split(r"[,，、;；\n]+", str(raw))
    out: list[str] = []
    seen: set[str] = set()
    for p in parts:
        t = _CONTROL_CHARS_RE.sub("", p).strip()
        if not t:
            continue
        t = t[:60]
        key = t.lower()
        if key not in seen:
            seen.add(key)
            out.append(t)
        if len(out) >= 50:
            break
    return out


def normalize_output_language(value: Any) -> Literal["zh", "en"]:
    """Normalize output_language to 'zh' or 'en' (defaulting empty/None to 'zh')."""
    if value is None:
        return "zh"
    v = str(value).strip().lower()
    if not v:
        return "zh"
    if v == "zh":
        return "zh"
    if v == "en":
        return "en"
    raise ValueError("output_language must be 'zh' or 'en'")


_BOOTSTRAP_CONFIG_FILES = (
    "watchlist.yaml",
    "tier1_labs.yaml",
    "feeds.yaml",
    "settings.example.yaml",
)


def resolve_runtime_paths(
    *,
    frozen: bool | None = None,
    executable: Path | str | None = None,
    meipass: Path | str | None = None,
    source_file: Path | str | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Resolve runtime directories across Source/Dev, Frozen Portable, and Frozen Installed modes."""
    is_frozen = bool(getattr(sys, "frozen", False)) if frozen is None else bool(frozen)
    env_map = os.environ if env is None else env

    if not is_frozen:
        base_dir = Path(source_file or __file__).resolve().parent.parent
        bundle_dir = base_dir
        config_dir = base_dir / "config"
        data_dir = base_dir / "data"
        static_dir = base_dir / "backend" / "static"
        mode = "dev"
    else:
        exe_dir = Path(executable or sys.executable).resolve().parent
        meipass_raw = meipass if meipass is not None else getattr(sys, "_MEIPASS", None)
        bundle_dir = Path(meipass_raw).resolve() if meipass_raw else exe_dir
        base_dir = exe_dir
        is_portable = (exe_dir / ".portable").exists() or env_map.get("AI_PULSE_PORTABLE") == "1"

        if is_portable:
            config_dir = exe_dir / "config"
            data_dir = exe_dir / "data"
            mode = "portable"
        else:
            local_app_data = (env_map.get("LOCALAPPDATA") or "").strip()
            user_root = (Path(local_app_data) if local_app_data else Path.home()) / "AI-Pulse"
            config_dir = user_root / "config"
            data_dir = user_root / "data"
            mode = "installed"

        external_static = exe_dir / "static"
        static_dir = external_static if (external_static / "index.html").exists() else (bundle_dir / "backend" / "static")

    return {
        "mode": mode,
        "base_dir": base_dir,
        "bundle_dir": bundle_dir,
        "config_dir": config_dir,
        "data_dir": data_dir,
        "thumbs_dir": data_dir / "thumbs",
        "logs_dir": data_dir / "logs",
        "exports_dir": data_dir / "exports",
        "edge_profile_dir": data_dir / "edge",
        "static_dir": static_dir,
        "db_path": data_dir / "ai_pulse.db",
        "lock_file_path": data_dir / ".pipeline.lock",
        "active_port_path": data_dir / ".active_port",
    }


_PATHS = resolve_runtime_paths()

RUNTIME_MODE: str = _PATHS["mode"]
BASE_DIR: Path = _PATHS["base_dir"]
BUNDLE_DIR: Path = _PATHS["bundle_dir"]
CONFIG_DIR: Path = _PATHS["config_dir"]
DATA_DIR: Path = _PATHS["data_dir"]
THUMBS_DIR: Path = _PATHS["thumbs_dir"]
LOGS_DIR: Path = _PATHS["logs_dir"]
EXPORTS_DIR: Path = _PATHS["exports_dir"]
EDGE_PROFILE_DIR: Path = _PATHS["edge_profile_dir"]
STATIC_DIR: Path = _PATHS["static_dir"]

DB_PATH: Path = _PATHS["db_path"]
LOCK_FILE_PATH: Path = _PATHS["lock_file_path"]
ACTIVE_PORT_PATH: Path = _PATHS["active_port_path"]

SETTINGS_PATH = CONFIG_DIR / "settings.yaml"
SETTINGS_EXAMPLE_PATH = CONFIG_DIR / "settings.example.yaml"
WATCHLIST_PATH = CONFIG_DIR / "watchlist.yaml"
TIER1_LABS_PATH = CONFIG_DIR / "tier1_labs.yaml"
FEEDS_PATH = CONFIG_DIR / "feeds.yaml"


def bootstrap_user_configs(
    *,
    config_dir: Path | None = None,
    bundle_dir: Path | None = None,
    base_dir: Path | None = None,
) -> list[str]:
    """Copy missing default YAML templates from bundle into user CONFIG_DIR without overwriting."""
    dst_dir = config_dir or CONFIG_DIR
    src_bundle_dir = (bundle_dir or BUNDLE_DIR) / "config"
    src_base_dir = (base_dir or BASE_DIR) / "config"

    dst_dir.mkdir(parents=True, exist_ok=True)
    copied: list[str] = []

    for filename in _BOOTSTRAP_CONFIG_FILES:
        dst = dst_dir / filename
        if dst.exists():
            continue
        src_candidates = [src_bundle_dir / filename]
        if src_base_dir != src_bundle_dir:
            src_candidates.append(src_base_dir / filename)
        for src in src_candidates:
            if not src.exists():
                continue
            try:
                if src.resolve() == dst.resolve():
                    break
            except Exception:
                pass
            try:
                shutil.copy2(src, dst)
                copied.append(filename)
            except Exception as exc:
                logger.warning("Failed to bootstrap config %s: %s", filename, exc)
            break
    return copied


def ensure_runtime_dirs() -> None:
    """Create local runtime directories (excluding lazy EDGE_PROFILE_DIR) and bootstrap configs."""
    for d in (DATA_DIR, THUMBS_DIR, LOGS_DIR, EXPORTS_DIR):
        d.mkdir(parents=True, exist_ok=True)
    bootstrap_user_configs()


def write_active_port(port: int, *, data_dir: Path | None = None) -> Path:
    """Persist the currently bound HTTP port to DATA_DIR/.active_port."""
    target_dir = data_dir or DATA_DIR
    target_dir.mkdir(parents=True, exist_ok=True)
    port_file = target_dir / ".active_port"
    tmp_path = target_dir / f".active_port.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        tmp_path.write_text(f"{int(port)}\n", encoding="utf-8")
        os.replace(tmp_path, port_file)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except Exception:
            pass
        port_file.write_text(f"{int(port)}\n", encoding="utf-8")
    return port_file


def read_active_port(default: int = 8765, *, data_dir: Path | None = None) -> int:
    """Read the active HTTP port from DATA_DIR/.active_port, falling back to `default`."""
    port_file = (data_dir or DATA_DIR) / ".active_port"
    if not port_file.exists():
        return int(default)
    try:
        raw = port_file.read_text(encoding="utf-8").strip()
        if not raw:
            return int(default)
        if raw.startswith(("http://", "https://")):
            parsed = urlparse(raw)
            if parsed.port and 1 <= parsed.port <= 65535:
                return int(parsed.port)
            return int(default)
        port = int(raw)
        if 1 <= port <= 65535:
            return port
    except Exception:
        pass
    return int(default)


def read_active_url(
    default_host: str = "127.0.0.1",
    default_port: int = 8765,
    *,
    data_dir: Path | None = None,
) -> str:
    """Return active local server URL based on DATA_DIR/.active_port."""
    port = read_active_port(default=default_port, data_dir=data_dir)
    return f"http://{default_host}:{port}"


def clear_active_port(expected_port: int | None = None, *, data_dir: Path | None = None) -> None:
    """Remove DATA_DIR/.active_port on clean shutdown (only if matching expected_port when given)."""
    port_file = (data_dir or DATA_DIR) / ".active_port"
    if not port_file.exists():
        return
    try:
        if expected_port is not None:
            current = read_active_port(default=-1, data_dir=data_dir)
            if current != int(expected_port):
                return
        port_file.unlink(missing_ok=True)
    except Exception:
        pass


def mask_secret(value: str) -> str:
    """Mask an API key/secret for safe UI display."""
    v = (value or "").strip()
    if not v:
        return ""
    if len(v) <= 8:
        return v[:2] + "..." + v[-2:] if len(v) > 4 else "..."
    return f"{v[:4]}...{v[-4:]}"


class AppSettings(BaseModel):
    """Runtime settings persisted in config/settings.yaml with env var overrides."""

    llm_provider: str = Field(default="gemini")
    gemini_model: str = Field(default="gemini-3-flash-preview")
    gemini_base_url: str = Field(default="")
    gemini_api_key: str = Field(default="")

    openai_base_url: str = Field(default="")
    openai_model: str = Field(default="")
    openai_api_key: str = Field(default="")

    github_token: str = Field(default="")

    x_tier: int = Field(default=0)
    x_api_key: str = Field(default="")

    track_a_ratio: int = Field(default=50, ge=0, le=100)
    daily_limit: int = Field(default=16, ge=4, le=40)
    llm_candidate_pool: int = Field(default=120, ge=30, le=200)
    user_focus_topics: str = Field(default="")
    output_language: Literal["zh", "en"] = Field(default="zh")

    proxy_url: str = Field(default="")
    schedule_time: str = Field(default="07:30")

    @field_validator("output_language", mode="before")
    @classmethod
    def _check_output_language(cls, v: Any) -> Literal["zh", "en"]:
        return normalize_output_language(v)

    @field_validator("gemini_model")
    @classmethod
    def _check_gemini_model(cls, v: str) -> str:
        return validate_gemini_model_name(v)

    @field_validator("gemini_base_url", "openai_base_url")
    @classmethod
    def _check_base_urls(cls, v: str) -> str:
        return validate_llm_base_url(v)

    def effective_gemini_key(self) -> str:
        return (self.gemini_api_key or os.environ.get("GEMINI_API_KEY", "")).strip()

    def effective_openai_key(self) -> str:
        return (self.openai_api_key or os.environ.get("OPENAI_API_KEY", "")).strip()

    def effective_github_token(self) -> str:
        return (self.github_token or os.environ.get("GITHUB_TOKEN", "")).strip()

    def effective_x_api_key(self) -> str:
        return (self.x_api_key or os.environ.get("X_API_KEY", "")).strip()

    def is_llm_configured(self) -> bool:
        """Return True when the active LLM provider has credentials or targets a local loopback endpoint."""
        provider = (self.llm_provider or "gemini").strip().lower()
        if provider == "openai":
            return bool(self.effective_openai_key() or is_loopback_url(self.openai_base_url))
        return bool(self.effective_gemini_key())

    def effective_proxy_url(self) -> str:
        if (self.proxy_url or "").strip():
            return self.proxy_url.strip()
        for env_name in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
            val = os.environ.get(env_name, "").strip()
            if val:
                return val
        return ""

    def to_public_dict(self) -> dict[str, Any]:
        """Exact shape matching GET /api/system/settings in API_CONTRACT.md."""
        g_key = self.effective_gemini_key()
        o_key = self.effective_openai_key()
        gh_key = self.effective_github_token()
        x_key = self.effective_x_api_key()
        return {
            "llm_provider": self.llm_provider,
            "gemini_model": self.gemini_model,
            "gemini_base_url": self.gemini_base_url,
            "gemini_api_key_masked": mask_secret(g_key),
            "has_gemini_key": bool(g_key),
            "openai_base_url": self.openai_base_url,
            "openai_model": self.openai_model,
            "has_openai_key": bool(o_key),
            "is_llm_configured": self.is_llm_configured(),
            "has_github_token": bool(gh_key),
            "x_tier": int(self.x_tier),
            "has_x_api_key": bool(x_key),
            "track_a_ratio": int(self.track_a_ratio),
            "daily_limit": int(self.daily_limit),
            "llm_candidate_pool": int(self.llm_candidate_pool),
            "user_focus_topics": self.user_focus_topics,
            "output_language": self.output_language,
            "proxy_url": self.proxy_url,
            "schedule_time": self.schedule_time,
            "dpapi_protected": is_dpapi_supported(),
        }


def load_settings() -> AppSettings:
    """Load settings from config/settings.yaml (falling back to settings.example.yaml)."""
    source_path = SETTINGS_PATH if SETTINGS_PATH.exists() else SETTINGS_EXAMPLE_PATH
    raw: dict[str, Any] = {}
    if source_path.exists():
        try:
            with source_path.open("r", encoding="utf-8") as fh:
                loaded = yaml.safe_load(fh)
                if isinstance(loaded, dict):
                    raw = dict(loaded)
        except Exception as exc:
            logger.warning("Failed to read settings YAML %s (%s); using defaults", source_path, exc)
            raw = {}

    for secret_key in SECRET_SETTING_KEYS:
        if secret_key in raw and isinstance(raw[secret_key], str):
            raw[secret_key] = unprotect_secret(raw[secret_key])

    try:
        return AppSettings(**raw)
    except ValidationError as exc:
        bad_fields = {str(err["loc"][0]) for err in exc.errors() if err.get("loc")}
        logger.warning(
            "Invalid settings fields in %s (dropped=%s); falling back to defaults for invalid entries: %s",
            source_path,
            sorted(bad_fields),
            redact_secrets(exc),
        )
        cleaned = {k: v for k, v in raw.items() if k not in bad_fields}
        try:
            return AppSettings(**cleaned)
        except ValidationError:
            return AppSettings()


def _atomic_write_yaml(path: Path, data: dict[str, Any]) -> None:
    """Atomically write a YAML mapping to disk using .tmp + fsync + os.replace."""
    target_dir = path.parent
    target_dir.mkdir(parents=True, exist_ok=True)
    tmp_path = target_dir / f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        with tmp_path.open("w", encoding="utf-8") as fh:
            yaml.safe_dump(data, fh, allow_unicode=True, sort_keys=False)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except Exception:
            pass
        raise
    _load_yaml_cached.cache_clear()


def save_settings(updates: dict[str, Any] | AppSettings) -> AppSettings:
    """Apply partial updates and persist atomically to config/settings.yaml under a lock."""
    with _SETTINGS_LOCK:
        current = load_settings()
        data = current.model_dump()
        updates_dict = updates.model_dump() if isinstance(updates, AppSettings) else updates

        secret_fields = set(SECRET_SETTING_KEYS)
        for key, val in updates_dict.items():
            if key not in data or val is None:
                continue
            if key in secret_fields:
                s_val = str(val).strip()
                # Never overwrite a secret with a masked placeholder containing "..."
                if "..." in s_val:
                    continue
                data[key] = s_val
            else:
                data[key] = val

        validated = AppSettings(**data)
        disk_payload = validated.model_dump()
        for key in SECRET_SETTING_KEYS:
            val = disk_payload.get(key, "")
            if isinstance(val, str) and val.strip():
                disk_payload[key] = protect_secret(val.strip())

        _atomic_write_yaml(SETTINGS_PATH, disk_payload)
        return validated


@lru_cache(maxsize=8)
def _load_yaml_cached(path_str: str, mtime: float) -> dict[str, Any]:
    path = Path(path_str)
    if not path.exists():
        return {}
    try:
        with path.open("r", encoding="utf-8") as fh:
            loaded = yaml.safe_load(fh)
            return loaded if isinstance(loaded, dict) else {}
    except Exception:
        return {}


def load_yaml_config(path: Path) -> dict[str, Any]:
    """Load a YAML config file with mtime-based cache invalidation."""
    mtime = path.stat().st_mtime if path.exists() else 0.0
    return _load_yaml_cached(str(path), mtime)


def _resolve_config_read_path(filename: str, fallback_path: Path) -> Path:
    """Prefer CONFIG_DIR/<filename> when present (respecting test isolation), else fallback_path."""
    candidate = CONFIG_DIR / filename
    if candidate.exists():
        return candidate
    return fallback_path


def load_watchlist() -> dict[str, Any]:
    return load_yaml_config(_resolve_config_read_path("watchlist.yaml", WATCHLIST_PATH))


def load_tier1_labs() -> dict[str, Any]:
    return load_yaml_config(_resolve_config_read_path("tier1_labs.yaml", TIER1_LABS_PATH))


def load_feeds(*, include_disabled: bool = False) -> list[dict[str, Any]]:
    data = load_yaml_config(_resolve_config_read_path("feeds.yaml", FEEDS_PATH))
    feeds = data.get("feeds", [])
    if not isinstance(feeds, list):
        return []
    if include_disabled:
        return [dict(f) for f in feeds if isinstance(f, dict)]
    return [dict(f) for f in feeds if isinstance(f, dict) and f.get("enabled", True) is not False]


def load_custom_sources() -> dict[str, Any]:
    """Load structured custom RSS feeds, focus topics, and GitHub watchlist entries."""
    raw_feeds = load_feeds(include_disabled=True)
    rss_feeds: list[dict[str, Any]] = []
    for item in raw_feeds:
        url = str(item.get("url") or "").strip()
        name = str(item.get("name") or url).strip()
        if not url:
            continue
        track = str(item.get("track_hint") or item.get("track") or "algorithmic").strip().lower()
        if track not in VALID_SOURCE_TRACKS:
            track = "algorithmic"
        try:
            pedigree = int(item.get("pedigree_bonus", 80))
        except Exception:
            pedigree = 80
        rss_feeds.append(
            {
                "name": name,
                "url": url,
                "track": track,
                "enabled": item.get("enabled", True) is not False,
                "pedigree_bonus": max(0, min(100, pedigree)),
            }
        )

    settings = load_settings()
    focus_topics = parse_focus_topics(settings.user_focus_topics)

    watchlist = load_watchlist()
    raw_gh = watchlist.get("github_watchlist", [])
    github_watchlist: list[dict[str, Any]] = []
    if isinstance(raw_gh, list):
        for entry in raw_gh:
            if not isinstance(entry, dict):
                continue
            repo = str(entry.get("repo") or "").strip()
            if not repo:
                continue
            track = str(entry.get("track") or "algorithmic").strip().lower()
            if track not in VALID_SOURCE_TRACKS:
                track = "algorithmic"
            label = str(entry.get("label") or repo).strip()
            github_watchlist.append(
                {
                    "repo": repo,
                    "label": label,
                    "track": track,
                }
            )

    return {
        "rss_feeds": rss_feeds,
        "focus_topics": focus_topics,
        "github_watchlist": github_watchlist,
    }


def save_custom_sources(payload: dict[str, Any]) -> dict[str, Any]:
    """Validate and atomically persist custom RSS feeds, GitHub watchlist, and focus topics."""
    if not isinstance(payload, dict):
        raise ValueError("Custom sources payload must be an object")

    with _SETTINGS_LOCK:
        # 1. RSS Feeds -> CONFIG_DIR / feeds.yaml
        if "rss_feeds" in payload and payload["rss_feeds"] is not None:
            raw_feeds = payload["rss_feeds"]
            if not isinstance(raw_feeds, list):
                raise ValueError("rss_feeds must be a list")
            if len(raw_feeds) > 60:
                raise ValueError("rss_feeds cannot exceed 60 entries")

            existing_feeds_path = _resolve_config_read_path("feeds.yaml", FEEDS_PATH)
            existing_feeds_doc = dict(load_yaml_config(existing_feeds_path))
            existing_bonus_by_url: dict[str, int] = {}
            for old in existing_feeds_doc.get("feeds") or []:
                if isinstance(old, dict) and old.get("url"):
                    try:
                        existing_bonus_by_url[str(old["url"]).strip()] = int(old.get("pedigree_bonus", 80))
                    except Exception:
                        pass

            normalized_feeds: list[dict[str, Any]] = []
            seen_urls: set[str] = set()
            for entry in raw_feeds:
                if not isinstance(entry, dict):
                    raise ValueError("Each RSS feed entry must be an object")
                name = _CONTROL_CHARS_RE.sub("", str(entry.get("name") or "")).strip()
                if not name:
                    raise ValueError("RSS feed name must be non-empty")
                if len(name) > 100:
                    raise ValueError("RSS feed name must be <= 100 characters")

                url = validate_custom_rss_url(str(entry.get("url") or ""))
                url_key = url.lower()
                if url_key in seen_urls:
                    continue
                seen_urls.add(url_key)

                track = str(entry.get("track") or entry.get("track_hint") or "algorithmic").strip().lower()
                if track not in VALID_SOURCE_TRACKS:
                    raise ValueError(f"Invalid RSS feed track: {track!r}")

                enabled = bool(entry.get("enabled", True))
                raw_bonus = entry.get("pedigree_bonus")
                if raw_bonus is None:
                    pedigree_bonus = existing_bonus_by_url.get(url, 80)
                else:
                    pedigree_bonus = max(0, min(100, int(raw_bonus)))

                normalized_feeds.append(
                    {
                        "name": name,
                        "url": url,
                        "track_hint": track,
                        "pedigree_bonus": pedigree_bonus,
                        "enabled": enabled,
                    }
                )

            existing_feeds_doc["feeds"] = normalized_feeds
            _atomic_write_yaml(CONFIG_DIR / "feeds.yaml", existing_feeds_doc)

        # 2. GitHub Watchlist -> CONFIG_DIR / watchlist.yaml (preserving all existing keys!)
        if "github_watchlist" in payload and payload["github_watchlist"] is not None:
            raw_gh = payload["github_watchlist"]
            if not isinstance(raw_gh, list):
                raise ValueError("github_watchlist must be a list")
            if len(raw_gh) > 50:
                raise ValueError("github_watchlist cannot exceed 50 entries")

            existing_wl_path = _resolve_config_read_path("watchlist.yaml", WATCHLIST_PATH)
            existing_wl_doc = dict(load_yaml_config(existing_wl_path))

            normalized_gh: list[dict[str, Any]] = []
            seen_repos: set[str] = set()
            for entry in raw_gh:
                if not isinstance(entry, dict):
                    raise ValueError("Each github_watchlist entry must be an object")
                repo = validate_github_repo_slug(str(entry.get("repo") or ""))
                repo_key = repo.lower()
                if repo_key in seen_repos:
                    continue
                seen_repos.add(repo_key)

                label = _CONTROL_CHARS_RE.sub("", str(entry.get("label") or "")).strip() or repo
                if len(label) > 100:
                    raise ValueError("GitHub watchlist label must be <= 100 characters")

                track = str(entry.get("track") or "algorithmic").strip().lower()
                if track not in VALID_SOURCE_TRACKS:
                    raise ValueError(f"Invalid GitHub watchlist track: {track!r}")

                normalized_gh.append(
                    {
                        "repo": repo,
                        "label": label,
                        "track": track,
                    }
                )

            existing_wl_doc["github_watchlist"] = normalized_gh
            _atomic_write_yaml(CONFIG_DIR / "watchlist.yaml", existing_wl_doc)

        # 3. Focus Topics -> settings.yaml user_focus_topics
        if "focus_topics" in payload and payload["focus_topics"] is not None:
            clean_topics = validate_focus_topics_list(payload["focus_topics"])
            save_settings({"user_focus_topics": ", ".join(clean_topics)})

        return load_custom_sources()
