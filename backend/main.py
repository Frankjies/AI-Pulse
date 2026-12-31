"""AI Pulse FastAPI Application & CLI Entrypoint (--serve | --sync-once | --desktop)."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import re
from datetime import datetime
from logging.handlers import RotatingFileHandler
import socket
import sys
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

# Ensure project root is on sys.path when executed directly (e.g. python backend/main.py)
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if not getattr(sys, "frozen", False) and str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from backend.config import (
    APP_VERSION,
    LOGS_DIR,
    STATIC_DIR,
    THUMBS_DIR,
    clear_active_port,
    ensure_runtime_dirs,
    load_settings,
    read_active_port,
    redact_secrets,
    write_active_port,
)

class _SecretRedactingFilter(logging.Filter):
    """Defense-in-depth log filter ensuring API keys/tokens are never written to disk."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
            redacted = redact_secrets(msg)
            if redacted != msg:
                record.msg = redacted
                record.args = ()
        except Exception:
            pass
        return True


class _LoggerWriter:
    """Line-buffering stdio stream wrapper routing stdout/stderr through logging.

    Prevents opening a raw duplicate file handle on desktop.log (which causes Windows
    RotatingFileHandler WinError 32 on rotation) and applies _SecretRedactingFilter.
    """

    encoding = "utf-8"

    def __init__(self, target_logger: logging.Logger, level: int = logging.INFO) -> None:
        self._logger = target_logger
        self._level = level
        self._buf = ""
        self._lock = threading.Lock()

    def write(self, message: str) -> int:
        if not message:
            return 0
        text = str(message)
        with self._lock:
            self._buf += text
            while "\n" in self._buf:
                line, self._buf = self._buf.split("\n", 1)
                cleaned = line.rstrip("\r")
                if cleaned:
                    self._logger.log(self._level, "%s", cleaned)
        return len(text)

    def flush(self) -> None:
        with self._lock:
            cleaned = self._buf.rstrip("\r\n")
            self._buf = ""
            if cleaned:
                self._logger.log(self._level, "%s", cleaned)

    def isatty(self) -> bool:
        return False


def _configure_logging() -> tuple[RotatingFileHandler, list[logging.Handler]]:
    """Configure RotatingFileHandler + secret redaction and safe pythonw stdio redirection."""
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    log_path = LOGS_DIR / "desktop.log"

    rotating_handler = RotatingFileHandler(
        str(log_path),
        maxBytes=5 * 1024 * 1024,
        backupCount=3,
        encoding="utf-8",
        delay=True,
    )
    handlers: list[logging.Handler] = [rotating_handler]
    had_stdout = sys.stdout is not None and not isinstance(sys.stdout, _LoggerWriter)
    if had_stdout:
        handlers.append(logging.StreamHandler(sys.stdout))

    secret_filter = _SecretRedactingFilter()
    for handler in handlers:
        handler.addFilter(secret_filter)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=handlers,
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)

    # Guard against pythonw.exe / --windowed exe on Windows where sys.stdout / sys.stderr are None
    # (otherwise uvicorn's DefaultFormatter crashes on sys.stdout.isatty())
    if sys.stdout is None:
        sys.stdout = _LoggerWriter(logging.getLogger("ai_pulse.stdout"), logging.INFO)  # type: ignore[assignment]
    if sys.stderr is None:
        sys.stderr = _LoggerWriter(logging.getLogger("ai_pulse.stderr"), logging.ERROR)  # type: ignore[assignment]

    return rotating_handler, handlers


_DESKTOP_LOG_PATH = LOGS_DIR / "desktop.log"
_DESKTOP_LOG_HANDLER, _log_handlers = _configure_logging()
logger = logging.getLogger("ai_pulse.main")

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from backend import __version__
from backend.api.routes_digest import router as digest_router
from backend.api.routes_system import router as system_router
from backend.api.routes_vault import router as vault_router
from backend.api.routes_weekly import router as weekly_router
from backend.storage.db import get_db

_ALLOWED_LOCAL_HOSTS = {"127.0.0.1", "localhost", "testserver"}
_SENSITIVE_PATH_PREFIXES = ("api/", "media/", "config/", "data/", "backend/", "scripts/", "tests/", "docs/")
_SENSITIVE_EXACT_PATHS = {"api", "media", "config", "data", "backend"}
_SENSITIVE_EXTENSIONS = (".yaml", ".yml", ".db", ".sqlite", ".sqlite3", ".env", ".lock", ".log", ".py", ".pyc", ".key", ".pem")


def find_free_port(preferred: int = 8765, host: str = "127.0.0.1") -> int:
    """Return `preferred` if bindable on `host`, otherwise an OS-assigned free ephemeral port."""
    if preferred and 1 <= int(preferred) <= 65535:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            try:
                sock.bind((host, int(preferred)))
                return int(preferred)
            except OSError:
                pass
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((host, 0))
        return int(sock.getsockname()[1])


def _apply_security_headers(response) -> None:
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")


def create_app(active_port: int | None = None) -> FastAPI:
    ensure_runtime_dirs()
    get_db()

    allowed_ports = {8765}
    if active_port is not None and 1 <= int(active_port) <= 65535:
        allowed_ports.add(int(active_port))

    allow_origins: list[str] = []
    for port in sorted(allowed_ports):
        allow_origins.append(f"http://127.0.0.1:{port}")
        allow_origins.append(f"http://localhost:{port}")

    app = FastAPI(
        title="AI Pulse API",
        version=APP_VERSION,
        description="Local-first AI Signal Radar & Dual-Track Digest Engine",
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=allow_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.middleware("http")
    async def security_and_csrf_middleware(request: Request, call_next):
        if request.method in ("POST", "PUT", "DELETE", "PATCH") and request.url.path.startswith("/api/"):
            sec_fetch_site = (request.headers.get("sec-fetch-site") or "").strip().lower()
            if sec_fetch_site == "cross-site":
                resp = JSONResponse({"detail": "Cross-site mutating request blocked"}, status_code=403)
                _apply_security_headers(resp)
                return resp

            origin = (request.headers.get("origin") or "").strip()
            if origin:
                parsed_origin = urlparse(origin)
                origin_host = (parsed_origin.hostname or "").lower()
                origin_port = parsed_origin.port
                if origin_host not in _ALLOWED_LOCAL_HOSTS or (
                    origin_port is not None and origin_port not in allowed_ports
                ):
                    resp = JSONResponse({"detail": "Cross-origin mutating request blocked"}, status_code=403)
                    _apply_security_headers(resp)
                    return resp

            referer = (request.headers.get("referer") or "").strip()
            if referer:
                parsed_ref = urlparse(referer)
                ref_host = (parsed_ref.hostname or "").lower()
                ref_port = parsed_ref.port
                if ref_host and (
                    ref_host not in _ALLOWED_LOCAL_HOSTS
                    or (ref_port is not None and ref_port not in allowed_ports)
                ):
                    resp = JSONResponse({"detail": "Cross-origin referer blocked"}, status_code=403)
                    _apply_security_headers(resp)
                    return resp

        response = await call_next(request)
        _apply_security_headers(response)
        return response

    app.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=["127.0.0.1", "localhost", "testserver"],
    )

    # Register exact API_CONTRACT routes
    app.include_router(digest_router)
    app.include_router(vault_router)
    app.include_router(weekly_router)
    app.include_router(system_router)

    # Static media thumbnails: GET /media/thumbs/{filename}
    app.mount("/media/thumbs", StaticFiles(directory=str(THUMBS_DIR)), name="media_thumbs")

    # Mount frontend assets cleanly if backend/static/assets exists (owned by frontend engineer)
    assets_dir = STATIC_DIR / "assets"
    if assets_dir.exists() and assets_dir.is_dir():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="static_assets")

    @app.get("/", include_in_schema=False)
    async def serve_root():
        index_file = STATIC_DIR / "index.html"
        if index_file.exists():
            return FileResponse(
                str(index_file),
                headers={"Cache-Control": "no-store, no-cache, must-revalidate", "Pragma": "no-cache"},
            )
        return HTMLResponse(
            content=(
                "<html><head><meta charset='utf-8'><title>AI Pulse Backend</title></head>"
                "<body style='font-family:system-ui;background:#0b1120;color:#e2e8f0;padding:40px;'>"
                "<h1>AI Pulse Backend Running</h1>"
                "<p>API is ready at <a href='/api/digest' style='color:#38bdf8;'>/api/digest</a> "
                "and <a href='/api/system/status' style='color:#38bdf8;'>/api/system/status</a>.</p>"
                "<p>Place frontend build files in <code>backend/static/</code> to load the UI.</p>"
                "</body></html>"
            )
        )

    @app.get("/{full_path:path}", include_in_schema=False)
    async def serve_spa_or_static(full_path: str, request: Request):
        raw_path = (request.scope.get("raw_path") or b"").decode("latin-1", errors="ignore").lower()
        low = full_path.lower().lstrip("/")

        # Strictly reject traversal attempts, sensitive paths, and sensitive file extensions
        if (
            ".." in full_path
            or "\\" in full_path
            or "%2e" in raw_path
            or "%5c" in raw_path
            or low in _SENSITIVE_EXACT_PATHS
            or low.startswith(_SENSITIVE_PATH_PREFIXES)
            or low.startswith(".")
            or any(low.endswith(ext) for ext in _SENSITIVE_EXTENSIONS)
        ):
            raise HTTPException(status_code=404, detail="Not found")

        if STATIC_DIR.exists():
            static_root = STATIC_DIR.resolve()
            candidate = (STATIC_DIR / full_path).resolve()
            try:
                candidate.relative_to(static_root)
            except ValueError:
                raise HTTPException(status_code=404, detail="Not found")

            if candidate.is_file():
                return FileResponse(str(candidate))

            index_file = STATIC_DIR / "index.html"
            if index_file.exists():
                return FileResponse(
                    str(index_file),
                    headers={"Cache-Control": "no-store, no-cache, must-revalidate", "Pragma": "no-cache"},
                )

        raise HTTPException(status_code=404, detail="Resource not found")

    return app


app = create_app()


def _wait_for_server(url: str, timeout_sec: float = 10.0) -> bool:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    deadline = time.time() + timeout_sec
    while time.time() < deadline:
        try:
            with opener.open(f"{url}/api/system/status", timeout=1.5) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            time.sleep(0.2)
    return False


def _acquire_desktop_mutex() -> tuple[bool, object | None]:
    """Ensure only ONE AI Pulse desktop instance runs on Windows (prevents duplicate windows)."""
    if sys.platform != "win32":
        return True, None
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.CreateMutexW(None, False, "Local\\AI_Pulse_Desktop_SingleInstance_v1")
        ERROR_ALREADY_EXISTS = 183
        if kernel32.GetLastError() == ERROR_ALREADY_EXISTS:
            if handle:
                kernel32.CloseHandle(handle)
            return False, None
        return True, handle
    except Exception:
        return True, None


def _focus_existing_window() -> bool:
    """Bring existing AI Pulse desktop window to the foreground on Windows."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes

        user32 = ctypes.windll.user32
        for title in ("AI Pulse - Daily AI Radar", "AI Pulse — 每日 AI 灵感雷达"):
            hwnd = user32.FindWindowW(None, title)
            if hwnd:
                SW_RESTORE = 9
                user32.ShowWindow(hwnd, SW_RESTORE)
                user32.SetForegroundWindow(hwnd)
                return True
    except Exception:
        pass
    return False


def _parse_schedule_hhmm(schedule_time: str = "07:30") -> tuple[int, int]:
    """Parse HH:MM schedule string cleanly, falling back to (7, 30)."""
    m = re.match(r"^\s*(\d{1,2})\s*:\s*(\d{1,2})\s*$", str(schedule_time or ""))
    if not m:
        return 7, 30
    hh = max(0, min(23, int(m.group(1))))
    mm = max(0, min(59, int(m.group(2))))
    return hh, mm


def should_run_daily_auto_sync(
    now_local: datetime,
    schedule_time: str,
    already_synced_today: bool,
) -> bool:
    """Return True when local time has reached schedule_time today and today has not yet synced."""
    if already_synced_today:
        return False
    hh, mm = _parse_schedule_hhmm(schedule_time)
    scheduled_dt_today = now_local.replace(hour=hh, minute=mm, second=0, microsecond=0)
    return now_local >= scheduled_dt_today


def _has_synced_today(repo: Any, today_str: str) -> bool:
    """Check whether today's digest has already been synced (compatible with/without has_synced_date)."""
    if hasattr(repo, "has_synced_date"):
        try:
            return bool(repo.has_synced_date(today_str))
        except Exception:
            pass
    try:
        digest = repo.get_digest(today_str)
        if not isinstance(digest, dict):
            return False
        if len(digest.get("items") or []) > 0:
            return True
        summary_stats = digest.get("summary_stats") or {}
        return int(summary_stats.get("selected_count") or 0) > 0
    except Exception:
        return False


def _is_sync_currently_running(tracker: Any) -> bool:
    """Return True if the in-memory sync tracker reports an active run."""
    if hasattr(tracker, "is_running") and tracker.is_running():
        return True
    snap_fn = getattr(tracker, "get_snapshot", None) or getattr(tracker, "snapshot", None)
    if callable(snap_fn):
        snap = snap_fn()
        if isinstance(snap, dict):
            return bool(snap.get("running") or snap.get("status") == "running")
    return False


_last_daily_auto_attempt_date: str | None = None
_last_daily_auto_attempt_monotonic: float = 0.0


def _start_background_scheduler_thread(
    stop_event: threading.Event,
    *,
    tick_seconds: int = 60,
    retry_cooldown_seconds: int = 1800,
) -> threading.Thread:
    """Start unified lightweight background scheduler (60s cadence) for daily auto-sync and Monday weekly refresh."""
    from backend.pipeline.runner import run_daily_pipeline, sync_tracker
    from backend.pipeline.weekly import maybe_auto_refresh_monday_weekly, should_run_scheduled_monday_check
    from backend.storage.repository import Repository

    def _loop() -> None:
        global _last_daily_auto_attempt_date, _last_daily_auto_attempt_monotonic
        # Short initial delay so startup finishes cleanly
        if stop_event.wait(5.0):
            return

        tick_count = 0
        while not stop_event.is_set():
            try:
                settings = load_settings()
                now_local = datetime.now().astimezone()
                today_str = now_local.strftime("%Y-%m-%d")

                # 1. Daily automatic sync check (every 60s, retries failed attempt at most once per 30 min)
                now_mono = time.monotonic()
                in_retry_cooldown = (
                    _last_daily_auto_attempt_date == today_str
                    and (now_mono - _last_daily_auto_attempt_monotonic) < retry_cooldown_seconds
                )
                if not in_retry_cooldown and not _is_sync_currently_running(sync_tracker):
                    repo = Repository()
                    already_synced = _has_synced_today(repo, today_str)
                    if should_run_daily_auto_sync(now_local, settings.schedule_time, already_synced):
                        _last_daily_auto_attempt_date = today_str
                        _last_daily_auto_attempt_monotonic = now_mono
                        logger.info(
                            "Scheduled daily auto-sync triggered for %s (schedule_time=%s)",
                            today_str,
                            settings.schedule_time,
                        )
                        try:
                            asyncio.run(run_daily_pipeline(force=False, notify=True))
                        except Exception as sync_exc:
                            logger.warning(
                                "Scheduled daily auto-sync failed (will retry after cooldown): %s",
                                redact_secrets(sync_exc),
                            )

                # 2. Monday weekly auto-refresh check (at startup tick 0, then every 15 minutes)
                if tick_count % 15 == 0:
                    if should_run_scheduled_monday_check(now=now_local, schedule_time=settings.schedule_time):
                        asyncio.run(maybe_auto_refresh_monday_weekly(settings=settings, now=now_local))
            except Exception as exc:
                logger.warning("Background scheduler cycle error: %s", redact_secrets(exc))

            tick_count += 1
            if stop_event.wait(max(5, int(tick_seconds))):
                break

    thread = threading.Thread(target=_loop, name="ai-pulse-background-scheduler", daemon=True)
    thread.start()
    return thread


# Backward-compatible alias
_start_weekly_scheduler_thread = _start_background_scheduler_thread


def main() -> None:
    parser = argparse.ArgumentParser(description="AI Pulse — Local-First Daily AI Signal Radar")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--serve", action="store_true", help="Start FastAPI server on 127.0.0.1:8765 (default)")
    mode.add_argument("--sync-once", action="store_true", help="Run one full daily sync pipeline and exit")
    mode.add_argument("--weekly-once", action="store_true", help="Generate/refresh this week's AI digest and exit")
    mode.add_argument("--desktop", action="store_true", help="Start FastAPI + native pywebview/Edge window + system tray")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8765, help="Bind port (default: 8765)")
    args = parser.parse_args()

    if args.sync_once:
        from backend.pipeline.runner import run_daily_pipeline

        result = asyncio.run(run_daily_pipeline(force=True, notify=True))
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return

    if args.weekly_once:
        from backend.pipeline.weekly import generate_weekly_digest

        result = asyncio.run(generate_weekly_digest(force=True))
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return

    run_desktop = args.desktop or (
        getattr(sys, "frozen", False)
        and not (args.serve or args.sync_once or args.weekly_once)
    )

    if run_desktop:
        from backend.desktop.tray import launch_edge_app, run_desktop_shell
        from backend.pipeline.runner import run_daily_pipeline

        acquired, _mutex_handle = _acquire_desktop_mutex()
        if not acquired:
            running_port = read_active_port(default=args.port)
            running_url = f"http://{args.host}:{running_port}"
            logger.info(
                "Another AI Pulse desktop instance is already running on %s; focusing existing window",
                running_url,
            )
            _wait_for_server(running_url, timeout_sec=5.0)
            if not _focus_existing_window():
                launch_edge_app(running_url)
            return

        # If a standalone --serve backend is already up on preferred/active port, attach desktop shell to it
        probe_ports = [args.port]
        active_port_hint = read_active_port(default=args.port)
        if active_port_hint not in probe_ports:
            probe_ports.append(active_port_hint)
        for probe_port in probe_ports:
            probe_url = f"http://{args.host}:{probe_port}"
            if _wait_for_server(probe_url, timeout_sec=0.6):
                logger.info("AI Pulse backend already listening at %s; attaching window", probe_url)
                if not _focus_existing_window():
                    launch_edge_app(probe_url)
                return

        bound_port = find_free_port(preferred=args.port, host=args.host)
        if bound_port != args.port:
            logger.warning("Preferred port %d is busy; dynamically bound to free port %d", args.port, bound_port)
        url = f"http://{args.host}:{bound_port}"
        active_app = app if bound_port == 8765 else create_app(active_port=bound_port)

        write_active_port(bound_port)

        config = uvicorn.Config(
            active_app,
            host=args.host,
            port=bound_port,
            log_config=None,
            access_log=False,
        )
        server = uvicorn.Server(config)
        srv_thread = threading.Thread(target=server.run, name="ai-pulse-uvicorn", daemon=True)
        srv_thread.start()

        if not _wait_for_server(url, timeout_sec=12.0):
            logger.error("FastAPI server failed to become ready at %s within 12s", url)
            clear_active_port(expected_port=bound_port)
            return

        logger.info("AI Pulse desktop server ready at %s", url)

        scheduler_stop = threading.Event()
        _start_background_scheduler_thread(scheduler_stop)

        def _sync_from_tray() -> None:
            try:
                asyncio.run(run_daily_pipeline(force=True, notify=True))
            except Exception as exc:
                logger.warning("Tray sync failed: %s", exc)

        try:
            run_desktop_shell(url, _sync_from_tray)
        finally:
            scheduler_stop.set()
            server.should_exit = True
            srv_thread.join(timeout=3.0)
            clear_active_port(expected_port=bound_port)
        return

    # Default: --serve
    bound_port = find_free_port(preferred=args.port, host=args.host)
    if bound_port != args.port:
        logger.warning("Preferred port %d is busy; dynamically bound to free port %d", args.port, bound_port)
    active_app = app if bound_port == 8765 else create_app(active_port=bound_port)
    write_active_port(bound_port)

    scheduler_stop = threading.Event()
    _start_background_scheduler_thread(scheduler_stop)
    try:
        uvicorn.run(active_app, host=args.host, port=bound_port, log_level="info")
    finally:
        scheduler_stop.set()
        clear_active_port(expected_port=bound_port)


if __name__ == "__main__":
    main()
