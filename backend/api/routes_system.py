"""Live Sync, System Health, and Hot-Reload Settings API routes."""

from __future__ import annotations

import asyncio
import logging
import re
import time
import uuid
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Query
import httpx

from backend.api.schemas import CustomSourcesUpdate, SettingsUpdate, SyncRequest, WindowThemeUpdate
from backend.config import (
    APP_VERSION,
    is_loopback_url,
    load_custom_sources,
    load_settings,
    redact_secrets,
    sanitize_http_url,
    save_custom_sources,
    save_settings,
)
from backend.desktop.tray import apply_windows_titlebar_theme
from backend.pipeline.runner import datetime_tag, run_daily_pipeline, sync_tracker
from backend.pipeline.scorer_stage2 import _build_direct_async_client, is_direct_cn_llm_host
from backend.storage.repository import Repository

logger = logging.getLogger("ai_pulse.api.system")
router = APIRouter(prefix="/api", tags=["system"])

_active_sync_task: asyncio.Task[Any] | None = None

_UPDATE_RELEASES_API_URL = "https://api.github.com/repos/Frankjies/AI-Pulse/releases/latest"
_UPDATE_RELEASES_PAGE_URL = "https://github.com/Frankjies/AI-Pulse/releases"
_UPDATE_CHECK_TIMEOUT_SECONDS = 10.0
_UPDATE_CACHE_TTL_SECONDS = 6 * 3600
_UPDATE_CHECK_CACHE: dict[str, Any] = {
    "expires_at": 0.0,
    "payload": None,
}


def _parse_semver(tag: str) -> tuple[int, int, int]:
    """Parse semver tag like 'v0.2.0', '0.1.1', or 'v1.2.3-beta.1' into (major, minor, patch)."""
    cleaned = str(tag or "").strip().lstrip("vV")
    m = re.search(r"(\d+)(?:\.(\d+))?(?:\.(\d+))?", cleaned)
    if not m:
        return (0, 0, 0)
    return (int(m.group(1)), int(m.group(2) or 0), int(m.group(3) or 0))


@router.post("/sync")
async def trigger_sync(body: SyncRequest | None = Body(default=None)) -> dict[str, Any]:
    global _active_sync_task
    force = body.force if body is not None else True

    if sync_tracker.is_running() or (_active_sync_task is not None and not _active_sync_task.done()):
        snap = sync_tracker.snapshot()
        return {
            "started": False,
            "run_id": snap.get("run_id") or "",
            "already_running": True,
        }

    preview_run_id = f"run_{datetime_tag()}_{uuid.uuid4().hex[:6]}"

    async def _bg_runner() -> None:
        try:
            await run_daily_pipeline(force=force, notify=False)
        except Exception as exc:
            logger.exception("Background sync failed: %s", exc)

    _active_sync_task = asyncio.create_task(_bg_runner())
    # Give the coroutine one tick so sync_tracker.start() initializes run_id cleanly
    await asyncio.sleep(0.05)
    snap = sync_tracker.snapshot()
    return {
        "started": True,
        "run_id": snap.get("run_id") or preview_run_id,
        "already_running": False,
    }


@router.get("/sync/status")
async def get_sync_status() -> dict[str, Any]:
    return sync_tracker.snapshot()


@router.get("/system/status")
async def get_system_status() -> dict[str, Any]:
    repo = Repository()
    status = repo.get_system_status()
    status["app_version"] = APP_VERSION
    return status


@router.get("/system/settings")
async def get_system_settings() -> dict[str, Any]:
    return load_settings().to_public_dict()


@router.post("/system/settings")
async def update_system_settings(body: SettingsUpdate) -> dict[str, Any]:
    updated = save_settings(body.model_dump(exclude_none=True))
    return {
        "ok": True,
        "settings": updated.to_public_dict(),
    }


@router.get("/system/sources/custom")
async def get_custom_sources() -> dict[str, Any]:
    """Return user-managed RSS feeds, focus topics, and GitHub watchlist."""
    return load_custom_sources()


@router.post("/system/sources/custom")
async def update_custom_sources(body: CustomSourcesUpdate) -> dict[str, Any]:
    """Validate and atomically save user-managed RSS feeds, focus topics, and GitHub watchlist."""
    try:
        updated = save_custom_sources(body.model_dump(exclude_none=True))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {
        "ok": True,
        "sources": updated,
    }


@router.post("/system/window-theme")
async def sync_window_theme(body: WindowThemeUpdate) -> dict[str, Any]:
    """Sync the native Windows pywebview titlebar theme with the active frontend Dark/Light theme."""
    applied = False
    try:
        applied = bool(apply_windows_titlebar_theme(body.theme, retries=1))
    except Exception as exc:
        logger.debug("Optional native window theme sync skipped: %s", redact_secrets(exc))
    return {
        "ok": True,
        "theme": body.theme,
        "applied": applied,
    }


@router.get("/system/update-check")
async def check_for_updates(force: bool = Query(default=False)) -> dict[str, Any]:
    """Check GitHub Releases for a newer AI Pulse version with 6-hour in-memory caching."""
    from backend.ingest.base import build_async_client

    now_mono = time.monotonic()
    cached = _UPDATE_CHECK_CACHE.get("payload")
    if not force and isinstance(cached, dict) and now_mono < float(_UPDATE_CHECK_CACHE.get("expires_at") or 0.0):
        return dict(cached)

    checked_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    offline_payload: dict[str, Any] = {
        "current_version": APP_VERSION,
        "latest_version": None,
        "has_update": False,
        "release_url": _UPDATE_RELEASES_PAGE_URL,
        "release_name": "",
        "checked_at": checked_at,
        "offline": True,
    }

    settings = load_settings()
    try:
        async with build_async_client(
            settings,
            timeout=_UPDATE_CHECK_TIMEOUT_SECONDS,
            headers={
                "Accept": "application/vnd.github+json",
                "User-Agent": f"AI-Pulse/{APP_VERSION}",
            },
        ) as client:
            resp = await client.get(_UPDATE_RELEASES_API_URL)
            if resp.status_code != 200:
                return offline_payload
            data = resp.json()
            if not isinstance(data, dict):
                return offline_payload

            tag_name = str(data.get("tag_name") or "").strip()
            latest_version = tag_name.lstrip("vV") or None
            has_update = bool(
                latest_version and _parse_semver(latest_version) > _parse_semver(APP_VERSION)
            )
            release_url = sanitize_http_url(data.get("html_url")) or _UPDATE_RELEASES_PAGE_URL
            release_name = str(data.get("name") or tag_name or "").strip()

            payload: dict[str, Any] = {
                "current_version": APP_VERSION,
                "latest_version": latest_version,
                "has_update": has_update,
                "release_url": release_url,
                "release_name": release_name,
                "checked_at": checked_at,
                "offline": False,
            }
            _UPDATE_CHECK_CACHE["payload"] = payload
            _UPDATE_CHECK_CACHE["expires_at"] = now_mono + _UPDATE_CACHE_TTL_SECONDS
            return dict(payload)
    except Exception as exc:
        logger.debug("Update check skipped (offline/error): %s", redact_secrets(exc))
        return offline_payload


@router.get("/system/models")
async def list_available_models() -> dict[str, Any]:
    """Fetch live available text-generation models from the user's configured Gemini / OpenAI API."""
    from backend.ingest.base import build_async_client

    settings = load_settings()
    provider = (settings.llm_provider or "gemini").strip().lower()
    exclude_terms = ("tts", "image", "nano-banana", "transcribe", "robotics", "computer-use", "embedding", "aqa")

    try:
        if provider == "gemini":
            async with build_async_client(settings, timeout=15.0) as client:
                api_key = settings.effective_gemini_key()
                if not api_key:
                    return {"ok": False, "models": [], "error": "尚未保存 GEMINI_API_KEY"}
                base = (settings.gemini_base_url or "https://generativelanguage.googleapis.com").rstrip("/")
                resp = await client.get(
                    f"{base}/v1beta/models",
                    params={"pageSize": 100},
                    headers={"x-goog-api-key": api_key},
                )
                if resp.status_code != 200:
                    return {
                        "ok": False,
                        "models": [],
                        "error": redact_secrets(f"HTTP {resp.status_code}: {resp.text[:220]}"),
                    }
                raw_models = resp.json().get("models") or []
                items = []
                for m in raw_models:
                    methods = m.get("supportedGenerationMethods") or []
                    if "generateContent" not in methods:
                        continue
                    mid = str(m.get("name") or "").replace("models/", "").strip()
                    low = mid.lower()
                    if not mid or "gemini" not in low or any(ex in low for ex in exclude_terms):
                        continue
                    items.append({"id": mid, "label": str(m.get("displayName") or mid)})
                return {"ok": True, "provider": "gemini", "models": items}
        else:
            base = (settings.openai_base_url or "https://api.openai.com/v1").rstrip("/")
            if not settings.is_llm_configured():
                return {"ok": False, "models": [], "error": "尚未保存 OpenAI 兼容 API Key（本地 Ollama 请填写 http://127.0.0.1:11434/v1）"}
            async with build_async_client(settings, timeout=15.0, target_url=base) as client:
                headers = {}
                if settings.effective_openai_key():
                    headers["Authorization"] = f"Bearer {settings.effective_openai_key()}"
                try:
                    resp = await client.get(f"{base}/models", headers=headers)
                except (httpx.ProxyError, httpx.ConnectError, httpx.ConnectTimeout) as exc:
                    if settings.effective_proxy_url() and is_direct_cn_llm_host(base):
                        logger.warning(
                            "Proxied /models request to CN LLM host %s failed (%s); retrying direct",
                            base,
                            type(exc).__name__,
                        )
                        async with _build_direct_async_client(15.0) as direct_client:
                            resp = await direct_client.get(f"{base}/models", headers=headers)
                    else:
                        raise
                if resp.status_code != 200:
                    return {
                        "ok": False,
                        "models": [],
                        "error": redact_secrets(f"HTTP {resp.status_code}: {resp.text[:220]}"),
                    }
                raw_models = resp.json().get("data") or []
                items = [{"id": str(m.get("id")), "label": str(m.get("id"))} for m in raw_models if m.get("id")]
                return {"ok": True, "provider": "openai", "models": items[:60]}
    except Exception as exc:
        return {"ok": False, "models": [], "error": redact_secrets(f"{type(exc).__name__}: {exc}")}


@router.post("/system/test-llm")
async def test_llm_connection() -> dict[str, Any]:
    """Send a tiny 20-token ping to verify the configured Gemini / OpenAI API Key & Model ID."""
    import time
    from backend.ingest.base import build_async_client

    settings = load_settings()
    provider = (settings.llm_provider or "gemini").strip().lower()
    t0 = time.perf_counter()

    try:
        if provider == "gemini":
            async with build_async_client(settings, timeout=20.0) as client:
                api_key = settings.effective_gemini_key()
                if not api_key:
                    return {"ok": False, "error": "尚未保存 GEMINI_API_KEY，请先填写并点击保存配置。"}
                model = (settings.gemini_model or "gemini-2.5-flash").strip()
                base = (settings.gemini_base_url or "https://generativelanguage.googleapis.com").rstrip("/")
                url = f"{base}/v1beta/models/{model}:generateContent"
                resp = await client.post(
                    url,
                    headers={"x-goog-api-key": api_key},
                    json={
                        "contents": [{"role": "user", "parts": [{"text": 'Reply with JSON {"status":"ok","msg":"连通成功"}'}]}],
                        "generationConfig": {"temperature": 0.0, "responseMimeType": "application/json"},
                    },
                )
                ms = int((time.perf_counter() - t0) * 1000)
                if resp.status_code != 200:
                    return {
                        "ok": False,
                        "model": model,
                        "latency_ms": ms,
                        "error": redact_secrets(f"HTTP {resp.status_code}: {resp.text[:260]}"),
                    }
                data = resp.json()
                parts = ((data.get("candidates") or [{}])[0].get("content") or {}).get("parts") or []
                reply = "".join(str(p.get("text") or "") for p in parts).strip()
                return {"ok": True, "provider": "gemini", "model": model, "latency_ms": ms, "reply": reply[:120]}
        else:
            base_url = (settings.openai_base_url or "https://api.openai.com/v1").rstrip("/")
            if not settings.is_llm_configured():
                return {
                    "ok": False,
                    "error": "尚未保存 OpenAI 兼容 API Key（如使用本地 Ollama，请填写 http://127.0.0.1:11434/v1 并保存）。",
                }
            timeout_sec = 45.0 if is_loopback_url(base_url) else 20.0
            direct_used = False
            model = (settings.openai_model or "gpt-4o-mini").strip()
            headers = {"Content-Type": "application/json"}
            if settings.effective_openai_key():
                headers["Authorization"] = f"Bearer {settings.effective_openai_key()}"
            payload: dict[str, Any] = {
                "model": model,
                "messages": [{"role": "user", "content": "Reply OK"}],
                "max_tokens": 16,
            }
            if "reasoner" not in model.lower():
                payload["temperature"] = 0.0

            async with build_async_client(settings, timeout=timeout_sec, target_url=base_url) as client:
                try:
                    resp = await client.post(
                        f"{base_url}/chat/completions",
                        headers=headers,
                        json=payload,
                    )
                except (httpx.ProxyError, httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadTimeout) as exc:
                    if settings.effective_proxy_url() and is_direct_cn_llm_host(base_url):
                        logger.warning(
                            "Proxied test-llm to CN LLM host %s failed (%s); retrying once via direct connection",
                            base_url,
                            type(exc).__name__,
                        )
                        direct_used = True
                        async with _build_direct_async_client(timeout_sec) as direct_client:
                            resp = await direct_client.post(
                                f"{base_url}/chat/completions",
                                headers=headers,
                                json=payload,
                            )
                    else:
                        raise
                ms = int((time.perf_counter() - t0) * 1000)
                if resp.status_code != 200:
                    return {
                        "ok": False,
                        "model": model,
                        "latency_ms": ms,
                        "error": redact_secrets(f"HTTP {resp.status_code}: {resp.text[:260]}"),
                    }
                data = resp.json()
                reply = str(((data.get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()
                res_payload: dict[str, Any] = {
                    "ok": True,
                    "provider": "openai",
                    "model": model,
                    "latency_ms": ms,
                    "reply": reply[:120],
                }
                if direct_used:
                    res_payload["direct_fallback"] = True
                return res_payload
    except Exception as exc:
        ms = int((time.perf_counter() - t0) * 1000)
        return {"ok": False, "latency_ms": ms, "error": redact_secrets(f"{type(exc).__name__}: {exc}")}
