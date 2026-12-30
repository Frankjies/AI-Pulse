"""Security, Fuzzing, Secret Leakage, XSS/URL Sanitization, and SSRF Guard Tests."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import subprocess
from pathlib import Path
from typing import Any, Callable

import httpx
import pytest
import yaml
from fastapi.testclient import TestClient

from backend.config import AppSettings, load_settings
from backend.ingest.base import download_thumbnail
from backend.pipeline.scorer_stage2 import run_stage2_scoring
from backend.security.dpapi import is_dpapi_blob, is_dpapi_supported, unprotect_secret
from backend.storage.repository import Repository

REPO_ROOT = Path(__file__).resolve().parent.parent
INDEX_HTML_PATH = REPO_ROOT / "backend" / "static" / "index.html"


# ==============================================================================
# 1. FTS5 Hostile Query Fuzzing
# ==============================================================================

HOSTILE_FTS_QUERIES = [
    '"unbalanced',
    '"""',
    "C++",
    "foo:bar",
    "OR NOT",
    "AND OR NOT",
    "***",
    "' OR 1=1--",
    "<script>alert(1)</script>",
    "NEAR/5 (alpha beta)",
    "() AND ()",
    "^title:test -exclude +must ~fuzz",
    "null\x00byte",
    "   ",
]


@pytest.mark.parametrize("payload", HOSTILE_FTS_QUERIES)
def test_fts5_hostile_query_fuzzing_vault(
    client: TestClient,
    repo: Repository,
    seed_canonical_item: Callable[..., dict[str, Any]],
    payload: str,
) -> None:
    """GET /api/vault?q=... must NEVER return HTTP 500 OperationalError on hostile FTS5 syntax."""
    seed_canonical_item(
        canonical_id="fts_seed_1",
        primary_title="Safe Alpha Diffusion Model",
        title_zh="安全扩散模型",
        one_liner="用于测试 FTS5 健壮性的正常条目",
    )
    repo.update_user_action("fts_seed_1", {"is_bookmarked": True, "user_note": "baseline note"})

    resp = client.get("/api/vault", params={"q": payload})
    assert resp.status_code == 200, f"Hostile query {payload!r} caused HTTP {resp.status_code}: {resp.text}"
    data = resp.json()
    assert "items" in data and "total" in data
    if payload == "' OR 1=1--":
        assert data["total"] == 0, "SQLi payload must not bypass FTS5 filter and dump unrelated records"


@pytest.mark.parametrize("payload", HOSTILE_FTS_QUERIES)
def test_fts5_hostile_query_fuzzing_digest(
    client: TestClient,
    seed_canonical_item: Callable[..., dict[str, Any]],
    payload: str,
) -> None:
    """GET /api/digest?q=... must NEVER return HTTP 500 OperationalError on hostile FTS5 syntax."""
    seed_canonical_item(
        digest_date="2026-12-29",
        canonical_id="fts_digest_1",
        primary_title="Safe Beta Reasoning Engine",
    )

    resp = client.get("/api/digest", params={"date": "2026-12-29", "q": payload})
    assert resp.status_code == 200, f"Hostile digest query {payload!r} caused HTTP {resp.status_code}: {resp.text}"
    data = resp.json()
    assert "items" in data
    if payload == "' OR 1=1--":
        assert len(data["items"]) == 0, "SQLi payload must not match unrelated digest items"


# ==============================================================================
# 2. Path Traversal Probes
# ==============================================================================

TRAVERSAL_PROBES = [
    "/media/thumbs/../../config/settings.yaml",
    "/media/thumbs/%2e%2e%2f%2e%2e%2fconfig%2fsettings.yaml",
    "/../config/settings.yaml",
    "/..%2fconfig%2fsettings.yaml",
    "/api/..%2fconfig/settings.yaml",
    "/api/%2e%2e/config/settings.yaml",
]


@pytest.mark.parametrize("probe_path", TRAVERSAL_PROBES)
def test_path_traversal_probes_blocked(
    client: TestClient,
    write_settings: Callable[..., AppSettings],
    probe_path: str,
) -> None:
    """Path traversal probes must return 400/404 and NEVER leak YAML config or secrets."""
    canary_secret = "AIzaSyCanaryTraversalSecret9999"
    canary_topic = "CANARY_YAML_SENTINEL_DO_NOT_LEAK_42"
    write_settings(gemini_api_key=canary_secret, user_focus_topics=canary_topic)

    resp = client.get(probe_path)
    body_text = resp.text

    assert canary_secret not in body_text, f"CRITICAL: Secret leaked via {probe_path}!"
    assert canary_topic not in body_text, f"CRITICAL: YAML config leaked via {probe_path}!"
    assert "gemini_api_key:" not in body_text, f"CRITICAL: YAML config leaked via {probe_path}!"
    assert resp.status_code in (400, 404), (
        f"Path traversal probe {probe_path!r} returned HTTP {resp.status_code} instead of 400/404 "
        f"(content-type={resp.headers.get('content-type')}; SPA catch-all swallowed traversal path)"
    )


# ==============================================================================
# 3. Secret Masking & Leakage
# ==============================================================================


def test_settings_api_masks_secrets_and_preserves_on_masked_post(
    client: TestClient,
    write_settings: Callable[..., AppSettings],
    isolated_env: dict[str, Path],
) -> None:
    """GET /api/system/settings never returns raw secrets; POST with masked '...' keeps existing secret."""
    raw_gemini = "AIzaSyUltraSecretTestKey1234569999"
    raw_openai = "sk-proj-UltraSecretOpenAI8888"
    raw_github = "ghp_UltraSecretGitHubToken7777"
    raw_x = "xkey_UltraSecretXApiKey6666"

    write_settings(
        gemini_api_key=raw_gemini,
        openai_api_key=raw_openai,
        github_token=raw_github,
        x_api_key=raw_x,
        daily_limit=16,
    )

    # 1. GET must never expose any raw secret
    r_get = client.get("/api/system/settings")
    assert r_get.status_code == 200
    raw_body = r_get.text
    for secret in (raw_gemini, raw_openai, raw_github, raw_x):
        assert secret not in raw_body, "Raw secret key leaked in GET /api/system/settings!"

    pub = r_get.json()
    assert pub["gemini_api_key_masked"] == "AIza...9999"
    assert pub["has_gemini_key"] is True
    assert pub["has_openai_key"] is True
    assert pub["has_github_token"] is True
    assert pub["has_x_api_key"] is True

    # 2. POST with masked placeholder "AIza...9999" must NOT overwrite stored secret
    r_post = client.post(
        "/api/system/settings",
        json={
            "gemini_api_key": "AIza...9999",
            "openai_api_key": "sk-p...8888",
            "github_token": "ghp_...7777",
            "x_api_key": "xkey...6666",
            "daily_limit": 20,
        },
    )
    assert r_post.status_code == 200
    assert raw_gemini not in r_post.text

    persisted = yaml.safe_load(isolated_env["settings_path"].read_text(encoding="utf-8"))
    if is_dpapi_supported():
        for key_name, raw_val in (
            ("gemini_api_key", raw_gemini),
            ("openai_api_key", raw_openai),
            ("github_token", raw_github),
            ("x_api_key", raw_x),
        ):
            assert is_dpapi_blob(persisted[key_name]), f"{key_name} must be DPAPI-encrypted in settings.yaml"
            assert persisted[key_name] != raw_val, f"{key_name} must not be stored in plaintext on Windows"
            assert unprotect_secret(persisted[key_name]) == raw_val
        reloaded = load_settings()
        assert reloaded.gemini_api_key == raw_gemini
        assert reloaded.openai_api_key == raw_openai
        assert reloaded.github_token == raw_github
        assert reloaded.x_api_key == raw_x
    else:
        assert persisted["gemini_api_key"] == raw_gemini
        assert persisted["openai_api_key"] == raw_openai
        assert persisted["github_token"] == raw_github
        assert persisted["x_api_key"] == raw_x
    assert persisted["daily_limit"] == 20


def test_test_llm_error_path_does_not_leak_api_key(
    client: TestClient,
    write_settings: Callable[..., AppSettings],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """POST /api/system/test-llm must NEVER expose raw GEMINI_API_KEY in response on transport/HTTP errors."""
    raw_gemini = "AIzaSySecretLeakProbeKey00001111"
    write_settings(llm_provider="gemini", gemini_api_key=raw_gemini, gemini_model="gemini-3-flash-preview")

    def _raising_handler(request: httpx.Request) -> httpx.Response:
        # Realistic httpx error: ConnectError / HTTPStatusError embeds the full request URL with ?key=...
        raise httpx.ConnectError(f"Failed to connect to {request.url}", request=request)

    transport = httpx.MockTransport(_raising_handler)
    import backend.ingest.base as ingest_base

    monkeypatch.setattr(
        ingest_base,
        "build_async_client",
        lambda settings, timeout=15.0, headers=None: httpx.AsyncClient(transport=transport),
    )

    resp = client.post("/api/system/test-llm")
    assert resp.status_code == 200
    body = resp.text
    assert raw_gemini not in body, f"CRITICAL: Raw GEMINI_API_KEY leaked in /api/system/test-llm error: {body}"


def test_stage2_gemini_error_logs_do_not_leak_api_key(
    make_canonical_entity: Callable[..., Any],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Stage 2 Gemini error handling must NEVER leak raw GEMINI_API_KEY into application logs."""
    raw_gemini = "AIzaSyStage2LogLeakProbe99887766"
    settings = AppSettings(
        llm_provider="gemini",
        gemini_api_key=raw_gemini,
        gemini_model="gemini-3-flash-preview",
    )

    def _failing_transport(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"Connection refused for {request.url}", request=request)

    transport = httpx.MockTransport(_failing_transport)
    import backend.pipeline.scorer_stage2 as s2_mod

    monkeypatch.setattr(
        s2_mod,
        "build_async_client",
        lambda s, timeout=65.0, headers=None: httpx.AsyncClient(transport=transport),
    )
    # Eliminate retry sleep in test
    async def _no_sleep(_delay: float) -> None:
        return None

    monkeypatch.setattr(asyncio, "sleep", _no_sleep)

    ent = make_canonical_entity(canonical_id="leak_test_1")
    with caplog.at_level(logging.DEBUG):
        asyncio.run(run_stage2_scoring([ent], settings=settings))

    full_logs = "\n".join(rec.getMessage() for rec in caplog.records)
    assert raw_gemini not in full_logs, f"CRITICAL: Raw GEMINI_API_KEY leaked into Stage 2 logs: {full_logs}"


# ==============================================================================
# 4. Unsafe URL Scheme & XSS Sanitization
# ==============================================================================


def test_unsafe_url_scheme_and_xss_payload_api_and_export(
    client: TestClient,
    repo: Repository,
    seed_canonical_item: Callable[..., dict[str, Any]],
) -> None:
    """Storing javascript: links and <img onerror> payloads must not pass unsafe URL schemes through API/export."""
    xss_title = '<img src=x onerror=alert(1)> Evil Paper'
    xss_note = 'Note with <script>alert("xss")</script> and <img src=x onerror=alert(2)>'
    seed_canonical_item(
        digest_date="2026-12-29",
        canonical_id="xss_item_1",
        primary_title=xss_title,
        title_zh=xss_title,
        links={
            "web": "javascript:alert(1)",
            "demo": "data:text/html,<script>alert(1)</script>",
            "github": "https://github.com/safe/repo",
        },
    )
    repo.update_user_action("xss_item_1", {"is_bookmarked": True, "user_note": xss_note})

    # Verify API digest response sanitizes javascript:/data: URLs
    r_digest = client.get("/api/digest", params={"date": "2026-12-29"})
    assert r_digest.status_code == 200
    items = r_digest.json()["items"]
    assert len(items) == 1
    links = items[0]["links"]
    for key, val in links.items():
        assert not str(val).strip().lower().startswith(("javascript:", "data:", "vbscript:")), (
            f"SECURITY BUG: Unsafe URL scheme returned by /api/digest in links[{key!r}]={val!r}"
        )

    # Verify Markdown export does not emit clickable javascript: links
    r_md = client.get("/api/vault/export.md")
    assert r_md.status_code == 200
    assert "javascript:alert(1)" not in r_md.text.lower(), (
        "SECURITY BUG: javascript: link emitted verbatim in /api/vault/export.md"
    )


def test_frontend_index_html_xss_escaping_and_javascript_url_blocking() -> None:
    """Verify frontend escHtml() escapes HTML/XSS and normalizeItem()/openDrawer() block javascript: URLs."""
    html_text = INDEX_HTML_PATH.read_text(encoding="utf-8")

    # Extract escHtml function and run via Node.js
    m_esc = re.search(r"function escHtml\s*\([^)]*\)\s*\{[\s\S]*?\n\s*\}", html_text)
    assert m_esc is not None, "Could not locate escHtml() in backend/static/index.html"

    node_script = f"""
{m_esc.group(0)}
const payload = '<img src=x onerror=alert(1)> & "quote"';
const out = escHtml(payload);
if (out.includes('<img') || out.includes('<script') || out.includes('"quote"')) {{
  console.error('XSS_NOT_ESCAPED:', out);
  process.exit(1);
}}
console.log('ESC_OK:', out);
"""
    res = subprocess.run(["node", "-e", node_script], capture_output=True, text=True, timeout=10)
    assert res.returncode == 0, f"escHtml check failed: {res.stderr}"

    # Verify normalizeItem() / drawer link rendering blocks javascript: and data: protocols
    m_norm = re.search(r"function normalizeItem\s*\(raw\)\s*\{[\s\S]*?\n\s{6}\}", html_text)
    assert m_norm is not None, "Could not locate normalizeItem() in backend/static/index.html"
    norm_code = m_norm.group(0)

    # Execute normalizeItem() in Node.js with minimal stubs and malicious links
    norm_harness = f"""
const TRACK_META = {{ creative: {{ accent: 'creative', label: 'Creative' }} }};
const REPRO_LABELS = {{ 2: 'Easy' }};
const ART_SEEDS = ['agent'];
function hashToSeed() {{ return 'agent'; }}
{norm_code}
const item = normalizeItem({{
  canonical_id: 'xss_1',
  primary_title: '<img src=x onerror=alert(1)>',
  links: {{
    web: 'javascript:alert(1)',
    demo: 'JAVASCRIPT:alert(2)',
    evil: 'data:text/html,<script>alert(3)</script>',
    github: 'https://github.com/safe/repo'
  }}
}});
console.log(JSON.stringify(item.links));
"""
    res_norm = subprocess.run(["node", "-e", norm_harness], capture_output=True, text=True, timeout=10)
    assert res_norm.returncode == 0, f"normalizeItem execution failed: {res_norm.stderr}"
    parsed_links = json.loads(res_norm.stdout.strip())
    for k, v in parsed_links.items():
        assert str(v).lower().startswith(("http://", "https://")), (
            f"SECURITY BUG in index.html normalizeItem(): unsafe link protocol survived: links[{k!r}]={v!r}"
        )


# ==============================================================================
# 5. SSRF / Oversized / Non-Image Thumbnail Download Guard
# ==============================================================================


def test_download_thumbnail_rejects_file_scheme(isolated_env: dict[str, Path]) -> None:
    """download_thumbnail must reject file:// scheme without making any HTTP request."""
    called = False

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(200, headers={"content-type": "image/png"}, content=b"\x89PNG" + b"0" * 4096)

    async def _run() -> str | None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as client:
            return await download_thumbnail(client, "file:///etc/passwd", slug="ssrf_file")

    result = asyncio.run(_run())
    assert result is None
    assert called is False
    assert list(isolated_env["thumbs_dir"].iterdir()) == []


@pytest.mark.parametrize(
    "ssrf_url",
    [
        "http://127.0.0.1:8765/api/system/settings",
        "http://localhost:8765/api/system/settings",
        "http://169.254.169.254/latest/meta-data/iam",
    ],
)
def test_download_thumbnail_blocks_ssrf_loopback_and_private_ips(
    isolated_env: dict[str, Path],
    ssrf_url: str,
) -> None:
    """download_thumbnail must refuse loopback/private/link-local targets BEFORE sending any HTTP request."""
    requests_sent: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        requests_sent.append(str(request.url))
        # Simulate an internal endpoint returning image-like bytes if SSRF guard is missing
        return httpx.Response(
            200,
            headers={"content-type": "image/png"},
            content=b"\x89PNG\r\n\x1a\n" + b"A" * 8192,
        )

    async def _run() -> str | None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as client:
            return await download_thumbnail(client, ssrf_url, slug="ssrf_probe")

    result = asyncio.run(_run())
    assert result is None, f"SSRF BUG: download_thumbnail accepted internal URL {ssrf_url}"
    assert requests_sent == [], f"SSRF BUG: Outbound HTTP request was actually sent to internal URL: {requests_sent}"
    assert list(isolated_env["thumbs_dir"].iterdir()) == []


def test_download_thumbnail_rejects_oversized_and_non_image_and_accepts_valid_png(
    isolated_env: dict[str, Path],
) -> None:
    """download_thumbnail must reject >5MB payloads, text/html, and tiny tracking pixels, while caching valid PNG."""
    oversized_bytes = b"\x89PNG\r\n\x1a\n" + (b"X" * (5 * 1024 * 1024 + 1024))
    valid_png = b"\x89PNG\r\n\x1a\n" + (b"V" * 16384)
    tiny_png = b"\x89PNG\r\n\x1a\n" + (b"T" * 100)

    def _handler(request: httpx.Request) -> httpx.Response:
        u = str(request.url)
        if "oversized" in u:
            return httpx.Response(200, headers={"content-type": "image/png"}, content=oversized_bytes)
        if "html" in u:
            return httpx.Response(200, headers={"content-type": "text/html; charset=utf-8"}, content=b"<html>hi</html>" * 500)
        if "tiny" in u:
            return httpx.Response(200, headers={"content-type": "image/png"}, content=tiny_png)
        if "valid" in u:
            return httpx.Response(200, headers={"content-type": "image/png"}, content=valid_png)
        return httpx.Response(404)

    async def _run() -> tuple[str | None, str | None, str | None, str | None]:
        async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as client:
            r_big = await download_thumbnail(client, "https://cdn.example.com/oversized.png", slug="big")
            r_html = await download_thumbnail(client, "https://cdn.example.com/page.html", slug="html")
            r_tiny = await download_thumbnail(client, "https://cdn.example.com/tiny.png", slug="tiny")
            r_ok = await download_thumbnail(client, "https://cdn.example.com/valid.png", slug="ok_img")
            return r_big, r_html, r_tiny, r_ok

    r_big, r_html, r_tiny, r_ok = asyncio.run(_run())
    assert r_big is None, "Oversized (>5MB) image must be rejected"
    assert r_html is None, "Non-image (text/html) response must be rejected"
    assert r_tiny is None, "Tiny (<2KB) tracking pixel must be rejected"
    assert r_ok is not None and r_ok.endswith(".png")
    saved = isolated_env["thumbs_dir"] / r_ok
    assert saved.exists() and saved.stat().st_size == len(valid_png)
