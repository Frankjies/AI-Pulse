"""Release readiness & multi-LLM reliability tests (P0/P1/P2 pre-upload audit coverage)."""

from __future__ import annotations

import asyncio
import http.server
import json
import logging
import socketserver
import threading
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

import httpx
import pytest
from fastapi.testclient import TestClient

import backend.main as main_mod
import backend.pipeline.scorer_stage2 as s2_mod
import backend.pipeline.weekly as weekly_mod
import backend.desktop.tray as tray_mod
from backend.config import AppSettings, is_loopback_url, load_settings
from backend.ingest.base import build_async_client
from backend.pipeline.canonicalizer import CanonicalEntity
from backend.pipeline.scorer_stage2 import run_stage2_scoring
from backend.pipeline.weekly import generate_weekly_digest, maybe_auto_refresh_monday_weekly
from backend.storage.repository import Repository, today_date_str


# ==============================================================================
# 1. [P0] _wait_for_server Bypasses System/Env Proxy via ProxyHandler({})
# ==============================================================================


def test_wait_for_server_uses_empty_proxy_handler_and_ignores_env_proxy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """_wait_for_server must use ProxyHandler({}) so localhost health probes never hit system proxy."""
    captured_handlers: list[Any] = []
    real_build_opener = urllib.request.build_opener

    def _spy_build_opener(*handlers: Any) -> Any:
        captured_handlers.extend(handlers)
        return real_build_opener(*handlers)

    monkeypatch.setattr(urllib.request, "build_opener", _spy_build_opener)
    # Poison env proxies to an unreachable port; ProxyHandler({}) must completely bypass them
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("ALL_PROXY", "socks5://127.0.0.1:1")

    class _StatusHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            if self.path == "/api/system/status":
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"ok":true}')
            else:
                self.send_response(404)
                self.end_headers()

        def log_message(self, format: str, *args: Any) -> None:
            return None

    with socketserver.TCPServer(("127.0.0.1", 0), _StatusHandler) as httpd:
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            ok = main_mod._wait_for_server(f"http://127.0.0.1:{port}", timeout_sec=3.0)
            assert ok is True
        finally:
            httpd.shutdown()

    proxy_handlers = [h for h in captured_handlers if isinstance(h, urllib.request.ProxyHandler)]
    assert len(proxy_handlers) == 1
    assert proxy_handlers[0].proxies == {}


# ==============================================================================
# 2. [P1] _LoggerWriter Stream Compatibility & Secret Redaction
# ==============================================================================


def test_logger_writer_interface_and_secret_redaction() -> None:
    """_LoggerWriter provides write/flush/isatty/encoding and flows through logging redaction."""
    records: list[str] = []

    class _CaptureHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record.getMessage())

    test_logger = logging.getLogger("ai_pulse.test_logger_writer")
    test_logger.handlers.clear()
    test_logger.propagate = False
    test_logger.setLevel(logging.INFO)
    cap_handler = _CaptureHandler()
    cap_handler.addFilter(main_mod._SecretRedactingFilter())
    test_logger.addHandler(cap_handler)

    writer = main_mod._LoggerWriter(test_logger, logging.INFO)
    assert writer.isatty() is False
    assert writer.encoding == "utf-8"

    secret = "AIzaSyLoggerWriterSecret1234567890"
    writer.write("hello ")
    assert records == []  # line-buffered until newline or flush
    writer.write(f"world key={secret}\npartial line")
    assert len(records) == 1
    assert secret not in records[0]
    assert "***REDACTED***" in records[0]

    writer.flush()
    assert len(records) == 2
    assert records[1] == "partial line"


# ==============================================================================
# 3. is_loopback_url & AppSettings.is_llm_configured() & Public Status/Settings
# ==============================================================================


def test_is_loopback_url_and_is_llm_configured_matrix(
    client: TestClient,
    write_settings: Callable[..., AppSettings],
) -> None:
    """Verify loopback detection and is_llm_configured across Gemini, remote OpenAI, and local Ollama."""
    assert is_loopback_url("http://127.0.0.1:11434/v1") is True
    assert is_loopback_url("http://localhost:11434/v1") is True
    assert is_loopback_url("http://[::1]:11434/v1") is True
    assert is_loopback_url("https://api.openai.com/v1") is False
    assert is_loopback_url("https://127.0.0.1.evil.example/v1") is False
    assert is_loopback_url("") is False

    # 1. Gemini without key -> False; with key -> True
    assert AppSettings(llm_provider="gemini", gemini_api_key="").is_llm_configured() is False
    assert AppSettings(llm_provider="gemini", gemini_api_key="AIzaSyTest1234567890").is_llm_configured() is True

    # 2. Remote OpenAI without key -> False; with key -> True
    remote_no_key = AppSettings(
        llm_provider="openai",
        openai_base_url="https://api.deepseek.com/v1",
        openai_model="deepseek-chat",
        openai_api_key="",
    )
    assert remote_no_key.is_llm_configured() is False
    assert remote_no_key.to_public_dict()["is_llm_configured"] is False

    remote_with_key = AppSettings(
        llm_provider="openai",
        openai_base_url="https://api.deepseek.com/v1",
        openai_model="deepseek-chat",
        openai_api_key="sk-test-1234567890",
    )
    assert remote_with_key.is_llm_configured() is True
    assert remote_with_key.to_public_dict()["is_llm_configured"] is True

    # 3. Local Ollama without key -> True
    ollama_local = AppSettings(
        llm_provider="openai",
        openai_base_url="http://127.0.0.1:11434/v1",
        openai_model="qwen2.5:7b",
        openai_api_key="",
    )
    assert ollama_local.is_llm_configured() is True
    assert ollama_local.to_public_dict()["is_llm_configured"] is True

    # Verify /api/system/settings and /api/system/status expose new fields
    write_settings(
        llm_provider="openai",
        openai_base_url="http://127.0.0.1:11434/v1",
        openai_model="qwen2.5:7b",
        openai_api_key="",
    )
    r_set = client.get("/api/system/settings")
    assert r_set.status_code == 200
    assert r_set.json()["is_llm_configured"] is True

    r_st = client.get("/api/system/status")
    assert r_st.status_code == 200
    st = r_st.json()
    assert st["openai_model"] == "qwen2.5:7b"
    assert st["has_openai_key"] is False
    assert st["is_llm_configured"] is True


# ==============================================================================
# 4. build_async_client Bypasses Proxy for Loopback target_url
# ==============================================================================


def test_build_async_client_skips_proxy_for_loopback_target_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Loopback target_url (e.g. Ollama) must disable proxy & trust_env even when proxy is configured."""
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:7890")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:7890")
    settings = AppSettings(proxy_url="http://127.0.0.1:7890")

    local_client = build_async_client(settings, target_url="http://127.0.0.1:11434/v1")
    try:
        assert local_client._trust_env is False
        assert local_client._mounts == {}
    finally:
        asyncio.run(local_client.aclose())

    remote_client = build_async_client(settings, target_url="https://api.openai.com/v1")
    try:
        assert remote_client._trust_env is True
        assert len(remote_client._mounts) > 0
    finally:
        asyncio.run(remote_client.aclose())


# ==============================================================================
# 5. load_settings() Graceful Recovery from Invalid Hand-Edited YAML
# ==============================================================================


def test_load_settings_recovers_gracefully_from_invalid_yaml(
    isolated_env: dict[str, Path],
    client: TestClient,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Invalid hand-edited fields in settings.yaml must log a warning and fall back cleanly (no HTTP 500)."""
    corrupt_yaml = (
        "llm_provider: gemini\n"
        "gemini_model: ../../bad/model/path\n"
        "openai_base_url: ftp://invalid.example/v1\n"
        "daily_limit: 999\n"
        "track_a_ratio: 65\n"
        "user_focus_topics: Sparse Attention\n"
    )
    isolated_env["settings_path"].write_text(corrupt_yaml, encoding="utf-8")

    with caplog.at_level(logging.WARNING, logger="ai_pulse.config"):
        loaded = load_settings()

    # Invalid fields fell back to safe defaults; valid fields were preserved!
    assert loaded.gemini_model == AppSettings().gemini_model
    assert loaded.openai_base_url == ""
    assert loaded.daily_limit == AppSettings().daily_limit
    assert loaded.track_a_ratio == 65
    assert loaded.user_focus_topics == "Sparse Attention"
    assert "Invalid settings fields" in caplog.text

    # API endpoints remain healthy (HTTP 200, never HTTP 500)
    r_set = client.get("/api/system/settings")
    assert r_set.status_code == 200
    assert r_set.json()["track_a_ratio"] == 65


# ==============================================================================
# 6. OpenAI-Compat 400/422 response_format Retry, Loopback Timeout, Gemini 429->2.5
# ==============================================================================


def test_openai_compat_400_response_format_retries_without_response_format_and_uses_local_timeout(
    make_canonical_entity: Callable[..., CanonicalEntity],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """On HTTP 400 with response_format, Stage 2 retries once without response_format and succeeds."""
    ent = make_canonical_entity(canonical_id="ollama_retry_1")
    settings = AppSettings(
        llm_provider="openai",
        openai_base_url="http://127.0.0.1:11434/v1",
        openai_model="qwen2.5:7b",
        openai_api_key="",
    )

    seen_payloads: list[dict[str, Any]] = []
    client_calls: list[dict[str, Any]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen_payloads.append(body)
        if "response_format" in body:
            return httpx.Response(400, json={"error": "response_format json_object not supported"})
        eval_payload = {
            "items": [
                {
                    "canonical_id": "ollama_retry_1",
                    "title_zh": "本地 Ollama 重试成功标题",
                    "one_liner": "在不支持 response_format 时自动去除该字段并完成解析。",
                    "why_it_matters": ["本地运行", "零成本", "自动降级重试"],
                    "mechanism_note": "自动剥离 response_format 并从纯文本提取 JSON。",
                    "track": "creative",
                    "sub_tags": ["本地推理", "开源生态"],
                    "repro_difficulty": 2,
                    "repro_note": "本地 Ollama 直接运行",
                    "read_time_min": 3,
                    "art_seed": "agent",
                    "algorithmic_depth": 7.4,
                    "creative_fun_factor": 8.6,
                    "slop_penalty": 0.0,
                }
            ]
        }
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "```json\n" + json.dumps(eval_payload, ensure_ascii=False) + "\n```"}}],
                "usage": {"prompt_tokens": 200, "completion_tokens": 150},
            },
        )

    def _fake_client(
        s: AppSettings,
        timeout: float = 65.0,
        headers: dict[str, str] | None = None,
        target_url: str | None = None,
    ) -> httpx.AsyncClient:
        client_calls.append({"timeout": timeout, "target_url": target_url})
        return httpx.AsyncClient(transport=httpx.MockTransport(_handler), timeout=timeout)

    monkeypatch.setattr(s2_mod, "build_async_client", _fake_client)

    metrics = asyncio.run(run_stage2_scoring([ent], settings=settings))
    assert len(client_calls) == 1
    assert client_calls[0]["timeout"] == 120.0
    assert client_calls[0]["target_url"] == "http://127.0.0.1:11434/v1"
    assert len(seen_payloads) == 2
    assert "response_format" in seen_payloads[0]
    assert "response_format" not in seen_payloads[1]
    assert metrics.batches_ok == 1
    assert ent.title_zh == "本地 Ollama 重试成功标题"
    assert ent.llm_model_used == "qwen2.5:7b"


def test_stage2_gemini_429_fails_over_to_gemini_2_5_flash(
    make_canonical_entity: Callable[..., CanonicalEntity],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When primary and 3.5-flash-lite hit 429/503, Stage 2 falls back all the way to gemini-2.5-flash."""
    ent = make_canonical_entity(canonical_id="gemini_429_item")
    settings = AppSettings(
        llm_provider="gemini",
        gemini_api_key="AIzaSyTest429FailoverKey123456",
        gemini_model="gemini-3-flash-preview",
    )
    called_urls: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        u = str(request.url)
        called_urls.append(u)
        if "gemini-3-flash-preview" in u:
            return httpx.Response(429, text="Resource exhausted")
        if "gemini-3.5-flash-lite" in u:
            return httpx.Response(404, text="Model not found for key")
        assert "gemini-2.5-flash" in u
        payload = {
            "items": [
                {
                    "canonical_id": "gemini_429_item",
                    "title_zh": "2.5 Flash 兜底成功标题",
                    "one_liner": "在预览模型 429 与 3.5 不可用时自动切换至 gemini-2.5-flash。",
                    "why_it_matters": ["稳定兜底", "兼容公开 Key", "高可用"],
                    "mechanism_note": "多级故障转移链。",
                    "track": "algorithmic",
                    "sub_tags": ["高可用"],
                    "repro_difficulty": 2,
                    "repro_note": "开箱即用",
                    "read_time_min": 2,
                    "art_seed": "kernel",
                    "algorithmic_depth": 8.0,
                    "creative_fun_factor": 7.0,
                    "slop_penalty": 0.0,
                }
            ]
        }
        return httpx.Response(
            200,
            json={
                "candidates": [{"content": {"parts": [{"text": json.dumps(payload, ensure_ascii=False)}]}}],
                "usageMetadata": {"promptTokenCount": 120, "candidatesTokenCount": 90},
            },
        )

    monkeypatch.setattr(
        s2_mod,
        "build_async_client",
        lambda s, timeout=65.0, headers=None: httpx.AsyncClient(transport=httpx.MockTransport(_handler)),
    )

    async def _no_sleep(_delay: float) -> None:
        return None

    monkeypatch.setattr(asyncio, "sleep", _no_sleep)

    metrics = asyncio.run(run_stage2_scoring([ent], settings=settings))
    assert metrics.batches_ok == 1
    assert any("gemini-2.5-flash" in u for u in called_urls)
    assert ent.title_zh == "2.5 Flash 兜底成功标题"


def test_stage2_openai_error_redacts_secret_and_weekly_openai_422_retries_without_response_format(
    repo: Repository,
    make_canonical_entity: Callable[..., CanonicalEntity],
    seed_canonical_item: Callable[..., dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """OpenAI HTTP errors redact sk- secrets in Stage 2; Weekly OpenAI 422 retries without response_format."""
    # 1. Stage 2 OpenAI secret redaction on error
    fake_sk = "sk-proj-OpenAISecretLeakCheck987654321"
    ent = make_canonical_entity(canonical_id="openai_err_1")
    err_settings = AppSettings(
        llm_provider="openai",
        openai_base_url="https://api.openai.com/v1",
        openai_model="gpt-4o-mini",
        openai_api_key=fake_sk,
    )

    def _err_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, text=f"Invalid API key provided: Bearer {fake_sk}")

    monkeypatch.setattr(
        s2_mod,
        "build_async_client",
        lambda s, timeout=65.0, headers=None, target_url=None: httpx.AsyncClient(
            transport=httpx.MockTransport(_err_handler), timeout=timeout
        ),
    )

    with caplog.at_level(logging.WARNING, logger="ai_pulse.pipeline.stage2"):
        m_err = asyncio.run(run_stage2_scoring([ent], settings=err_settings))
    assert m_err.batches_fallback == 1
    assert fake_sk not in caplog.text
    assert "***REDACTED***" in caplog.text

    # 2. Weekly OpenAI-compat 422 retry without response_format + loopback timeout/target_url
    seed_canonical_item(
        digest_date=today_date_str(),
        canonical_id="weekly_ollama_1",
        primary_title="LocalPulse: Fast Local Inference",
        title_zh="LocalPulse：本地高速推理引擎",
        track="algorithmic",
        sub_tags=["推理加速"],
        score_final=89.0,
        is_selected=True,
    )
    tz8 = timezone(timedelta(hours=8))
    wed = datetime(2026, 12, 30, 10, 0, tzinfo=tz8)
    ollama_settings = AppSettings(
        llm_provider="openai",
        openai_base_url="http://localhost:11434/v1",
        openai_model="qwen2.5:7b",
        openai_api_key="",
    )
    weekly_payloads: list[dict[str, Any]] = []
    weekly_client_meta: list[dict[str, Any]] = []

    def _weekly_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        weekly_payloads.append(body)
        if "response_format" in body:
            return httpx.Response(422, json={"error": "Unprocessable response_format"})
        out = {
            "headline": "本地推理引擎引爆本周 AI 开源生态",
            "executive_summary": "本周本地大模型推理与稀疏注意力内核持续提速。",
            "trends": [
                {"title": "本地推理全面提速", "detail": "单机消费卡已可流畅运行高效推理引擎。", "tag": "推理加速"}
            ],
            "item_notes": {"weekly_ollama_1": "本地 Ollama 无缝重试后生成的周报评语。"},
        }
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": json.dumps(out, ensure_ascii=False)}}],
                "usage": {"prompt_tokens": 300, "completion_tokens": 180},
            },
        )

    def _fake_weekly_client(
        s: AppSettings,
        timeout: float = 45.0,
        headers: dict[str, str] | None = None,
        target_url: str | None = None,
    ) -> httpx.AsyncClient:
        weekly_client_meta.append({"timeout": timeout, "target_url": target_url})
        return httpx.AsyncClient(transport=httpx.MockTransport(_weekly_handler), timeout=timeout)

    monkeypatch.setattr(weekly_mod, "build_async_client", _fake_weekly_client)

    digest = asyncio.run(generate_weekly_digest(force=True, repo=repo, settings=ollama_settings, now=wed))
    assert len(weekly_client_meta) == 1
    assert weekly_client_meta[0]["timeout"] == 120.0
    assert weekly_client_meta[0]["target_url"] == "http://localhost:11434/v1"
    assert len(weekly_payloads) == 2
    assert "response_format" in weekly_payloads[0]
    assert "response_format" not in weekly_payloads[1]
    assert digest["llm_model_used"] == "qwen2.5:7b"
    assert digest["headline"] == "本地推理引擎引爆本周 AI 开源生态"


# ==============================================================================
# 7. [P1] Empty Weekly Placeholder Never Blocks Regeneration Once Items Exist
# ==============================================================================


def test_empty_weekly_placeholder_regenerates_once_items_exist(
    repo: Repository,
    seed_canonical_item: Callable[..., dict[str, Any]],
) -> None:
    """Empty placeholder row must not block maybe_auto_refresh_monday_weekly(); empty DB auto runs skip write."""
    tz8 = timezone(timedelta(hours=8))
    monday = datetime(2026, 12, 28, 8, 0, tzinfo=tz8)
    wed = datetime(2026, 12, 30, 10, 0, tzinfo=tz8)
    no_key_settings = AppSettings(gemini_api_key="", openai_api_key="", openai_base_url="")

    # 1. On empty DB, Monday auto-scheduler must NOT persist an empty placeholder row
    ran_empty = asyncio.run(
        maybe_auto_refresh_monday_weekly(repo=repo, settings=no_key_settings, now=monday, allow_bootstrap=True)
    )
    assert ran_empty is False
    assert repo.list_weekly_keys() == []

    # 2. Simulate an empty placeholder row created manually before first sync
    placeholder = asyncio.run(
        generate_weekly_digest(force=False, repo=repo, settings=no_key_settings, now=wed)
    )
    assert placeholder["top_items"] == []
    assert placeholder["stats"]["milestone_count"] == 0
    assert repo.list_weekly_keys() == ["2026-W53"]

    # 3. First sync populates items -> maybe_auto_refresh_monday_weekly(allow_bootstrap=True) MUST regenerate!
    seed_canonical_item(
        digest_date=today_date_str(),
        canonical_id="weekly_regen_item_1",
        primary_title="PulseKernel: Sparse Attention Engine",
        title_zh="PulseKernel：稀疏注意力加速引擎",
        track="algorithmic",
        sub_tags=["推理加速"],
        score_final=91.5,
        is_selected=True,
    )
    regenerated = asyncio.run(
        maybe_auto_refresh_monday_weekly(repo=repo, settings=no_key_settings, now=wed, allow_bootstrap=True)
    )
    assert regenerated is True

    updated = repo.get_weekly_digest("2026-W53")
    assert updated is not None
    assert len(updated["top_items"]) == 1
    assert updated["stats"]["milestone_count"] == 1
    assert updated["top_items"][0]["item"]["canonical_id"] == "weekly_regen_item_1"

    # 4. Now that it is populated, repeated calls stay idempotent
    repeat = asyncio.run(
        maybe_auto_refresh_monday_weekly(repo=repo, settings=no_key_settings, now=wed, allow_bootstrap=True)
    )
    assert repeat is False


# ==============================================================================
# 8. [P2] Edge Fallback Waits on Edge Process Instead of Hanging Without Tray
# ==============================================================================


def test_edge_fallback_without_tray_waits_on_proc_and_exits_cleanly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When pywebview and pystray are unavailable, run_desktop_shell waits on Edge Popen and exits cleanly."""
    import builtins

    real_import = builtins.__import__

    def _block_webview(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "webview":
            raise ImportError("simulated missing pywebview")
        return real_import(name, *args, **kwargs)

    waited = {"called": False}

    class _FakeProc:
        def wait(self) -> int:
            waited["called"] = True
            return 0

    monkeypatch.setattr(builtins, "__import__", _block_webview)
    monkeypatch.setattr(tray_mod, "start_tray_icon", lambda *a, **kw: None)
    monkeypatch.setattr(tray_mod, "launch_edge_app", lambda url: _FakeProc())

    tray_mod.run_desktop_shell("http://127.0.0.1:8765", lambda: None)
    assert waited["called"] is True
