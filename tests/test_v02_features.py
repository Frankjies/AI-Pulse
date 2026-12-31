"""Comprehensive unit & API tests for AI Pulse v0.2 features.

Covers:
  - #9 Windows DPAPI local secret encryption & redaction
  - #1 Built-in daily auto-sync scheduler & has_synced_date
  - #2 Visual Custom Source Manager API (RSS, GitHub watchlist, focus topics + SSRF/slug guards)
  - #3 GitHub HTML per-run cache (0 duplicate outbound requests during thumbnail hydration)
  - #4 Single-card On-Demand Deep Dive (cache miss/hit, zero-key README extraction, LLM zh/en, Ollama $0, SSRF block)
  - #6 Instant In-Place Retranslate (en/zh while 100% preserving user_actions, scores, thumbnails, FTS5)
  - #8 In-App Update Check (semver compare, newer/same release, 6h cache, offline fallback)
  - Frontend v0.2 DOM hooks verification
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import httpx
import pytest
import yaml
from fastapi.testclient import TestClient

import backend.api.routes_system as routes_system_mod
import backend.config as cfg_mod
import backend.ingest.base as ingest_base_mod
import backend.pipeline.deep_dive as deep_dive_mod
import backend.pipeline.retranslate as retranslate_mod
import backend.pipeline.runner as runner_mod
from backend.config import AppSettings, load_settings, redact_secrets, save_settings
from backend.ingest.github_adapter import (
    cache_github_html,
    lookup_github_html,
    normalize_github_repo_key,
)
from backend.main import should_run_daily_auto_sync
from backend.security.dpapi import (
    DPAPI_PREFIX,
    is_dpapi_blob,
    is_dpapi_supported,
    protect_secret,
    unprotect_secret,
)
from backend.storage.repository import Repository

REPO_ROOT = Path(__file__).resolve().parent.parent
INDEX_HTML_PATH = REPO_ROOT / "backend" / "static" / "index.html"


# ==============================================================================
# 1. Feature #9: Windows DPAPI Local Secret Encryption
# ==============================================================================


def test_dpapi_roundtrip_idempotency_and_fallbacks() -> None:
    """protect_secret / unprotect_secret roundtrip, idempotency, legacy passthrough, corrupt blob fallback."""
    secret = "AIzaSyV02DpapiRoundtripSecret_987654321"

    # Empty & whitespace
    assert protect_secret("") == ""
    assert protect_secret("   ") == ""
    assert unprotect_secret("") == ""

    # Legacy plaintext passthrough
    assert unprotect_secret("legacy-plaintext-key-1234") == "legacy-plaintext-key-1234"

    # Corrupt DPAPI blobs gracefully return ""
    assert unprotect_secret(f"{DPAPI_PREFIX}!!!not-valid-base64!!!") == ""
    assert unprotect_secret(f"{DPAPI_PREFIX}QUJDRA==") == ""  # valid base64, invalid DPAPI ciphertext
    assert unprotect_secret(DPAPI_PREFIX) == ""

    protected = protect_secret(secret)
    if is_dpapi_supported():
        assert is_dpapi_blob(protected), "On Windows, protect_secret must return a dpapi:v1: blob"
        assert secret not in protected, "Plaintext secret must never appear inside DPAPI blob"
        # Idempotency: re-protecting a DPAPI blob returns the exact same blob
        assert protect_secret(protected) == protected
        # Roundtrip decryption
        assert unprotect_secret(protected) == secret
    else:
        assert protected == secret
        assert unprotect_secret(protected) == secret


def test_redact_secrets_hides_dpapi_blobs() -> None:
    """redact_secrets must scrub dpapi:v1:... blobs from logs and error strings."""
    sample_blob = "dpapi:v1:AQAAANCMnd8BFdERjHoAwE/Cl+sBAAAAExampleCipherBlob123456=="
    msg = f"Failed to parse setting gemini_api_key={sample_blob} at line 3"
    redacted = redact_secrets(msg)
    assert "ExampleCipherBlob" not in redacted
    assert "dpapi:v1:***REDACTED***" in redacted


def test_save_and_load_settings_encrypts_secrets_on_disk(
    isolated_env: dict[str, Path],
) -> None:
    """save_settings encrypts secret keys on disk (on Windows) and load_settings decrypts them cleanly."""
    raw_gemini = "AIzaSyDiskEncryptGeminiKey_112233"
    raw_openai = "sk-proj-DiskEncryptOpenAI_445566"
    raw_github = "ghp_DiskEncryptGitHubToken_778899"
    raw_x = "xkey_DiskEncryptXApiKey_001122"

    saved = save_settings(
        {
            "gemini_api_key": raw_gemini,
            "openai_api_key": raw_openai,
            "github_token": raw_github,
            "x_api_key": raw_x,
            "daily_limit": 18,
        }
    )
    assert saved.gemini_api_key == raw_gemini
    assert saved.github_token == raw_github

    raw_yaml = isolated_env["settings_path"].read_text(encoding="utf-8")
    persisted = yaml.safe_load(raw_yaml)
    assert persisted["daily_limit"] == 18

    if is_dpapi_supported():
        for key_name, raw_val in (
            ("gemini_api_key", raw_gemini),
            ("openai_api_key", raw_openai),
            ("github_token", raw_github),
            ("x_api_key", raw_x),
        ):
            assert is_dpapi_blob(persisted[key_name]), f"{key_name} must be DPAPI-encrypted on disk"
            assert raw_val not in raw_yaml, f"Plaintext {key_name} must not appear in settings.yaml"
            assert unprotect_secret(persisted[key_name]) == raw_val

    reloaded = load_settings()
    assert reloaded.gemini_api_key == raw_gemini
    assert reloaded.openai_api_key == raw_openai
    assert reloaded.github_token == raw_github
    assert reloaded.x_api_key == raw_x
    assert reloaded.to_public_dict()["dpapi_protected"] is is_dpapi_supported()


# ==============================================================================
# 2. Feature #1: Built-In Daily Auto-Sync Scheduler & has_synced_date
# ==============================================================================


def test_should_run_daily_auto_sync_schedule_boundaries() -> None:
    """Scheduler triggers at/after schedule_time only when today has not already synced."""
    tz = timezone.utc
    before_time = datetime(2026, 12, 30, 7, 29, 59, tzinfo=tz)
    exact_time = datetime(2026, 12, 30, 7, 30, 0, tzinfo=tz)
    after_time = datetime(2026, 12, 30, 10, 15, 0, tzinfo=tz)

    assert should_run_daily_auto_sync(before_time, "07:30", already_synced_today=False) is False
    assert should_run_daily_auto_sync(exact_time, "07:30", already_synced_today=False) is True
    assert should_run_daily_auto_sync(after_time, "07:30", already_synced_today=False) is True

    # Already synced today -> always skip
    assert should_run_daily_auto_sync(exact_time, "07:30", already_synced_today=True) is False
    assert should_run_daily_auto_sync(after_time, "07:30", already_synced_today=True) is False

    # Custom schedule time
    assert should_run_daily_auto_sync(datetime(2026, 12, 30, 9, 0, tzinfo=tz), "09:15", False) is False
    assert should_run_daily_auto_sync(datetime(2026, 12, 30, 9, 15, tzinfo=tz), "09:15", False) is True


def test_repo_has_synced_date_empty_vs_populated(
    repo: Repository,
    seed_canonical_item: Callable[..., dict[str, Any]],
) -> None:
    """repo.has_synced_date returns False when empty or unselected, True when >=1 selected item exists."""
    assert repo.has_synced_date("2026-12-30") is False

    # Unselected item alone does not count as synced edition
    seed_canonical_item(
        digest_date="2026-12-30",
        canonical_id="unselected_only_1",
        is_selected=False,
    )
    assert repo.has_synced_date("2026-12-30") is False

    # Selected item marks date as synced
    seed_canonical_item(
        digest_date="2026-12-30",
        canonical_id="selected_item_1",
        is_selected=True,
    )
    assert repo.has_synced_date("2026-12-30") is True
    assert repo.has_synced_date("2026-12-31") is False


# ==============================================================================
# 3. Feature #2: Visual Custom Source Manager API + SSRF & Slug Validation
# ==============================================================================


def test_custom_sources_api_roundtrip_preserves_watchlist_keys(
    client: TestClient,
    isolated_env: dict[str, Path],
) -> None:
    """GET/POST /api/system/sources/custom persists RSS, watchlist & topics while preserving extra watchlist keys."""
    cfg_dir = isolated_env["config_dir"]
    # Seed isolated feeds.yaml & watchlist.yaml with extra keys that MUST be preserved
    (cfg_dir / "feeds.yaml").write_text(
        yaml.safe_dump(
            {
                "feeds": [
                    {
                        "name": "Initial Lab Blog",
                        "url": "https://example.org/blog/rss.xml",
                        "track_hint": "algorithmic",
                        "pedigree_bonus": 85,
                        "enabled": True,
                    }
                ]
            },
            allow_unicode=True,
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    (cfg_dir / "watchlist.yaml").write_text(
        yaml.safe_dump(
            {
                "researchers": ["karpathy", "tri_dao"],
                "labs": ["openai", "deepmind"],
                "github_watchlist": [
                    {"repo": "vllm-project/vllm", "label": "vLLM", "track": "algorithmic"}
                ],
            },
            allow_unicode=True,
            sort_keys=False,
        ),
        encoding="utf-8",
    )

    r_get = client.get("/api/system/sources/custom")
    assert r_get.status_code == 200
    initial = r_get.json()
    assert len(initial["rss_feeds"]) == 1
    assert initial["rss_feeds"][0]["enabled"] is True
    assert initial["github_watchlist"][0]["repo"] == "vllm-project/vllm"

    payload = {
        "rss_feeds": [
            {
                "name": "Initial Lab Blog",
                "url": "https://example.org/blog/rss.xml",
                "track": "algorithmic",
                "enabled": False,
            },
            {
                "name": "Creative Shaders Feed",
                "url": "https://example.com/shaders/atom.xml",
                "track": "creative",
                "enabled": True,
            },
        ],
        "github_watchlist": [
            {"repo": "vllm-project/vllm", "label": "vLLM Engine", "track": "algorithmic"},
            {"repo": "ggerganov/llama.cpp", "label": "llama.cpp", "track": "hybrid"},
        ],
        "focus_topics": ["Sparse Attention", "WebGPU", "KV Cache"],
    }
    r_post = client.post("/api/system/sources/custom", json=payload)
    assert r_post.status_code == 200, r_post.text
    body = r_post.json()
    assert body["ok"] is True
    sources = body["sources"]
    assert len(sources["rss_feeds"]) == 2
    assert sources["rss_feeds"][0]["enabled"] is False
    assert sources["rss_feeds"][1]["track"] == "creative"
    assert [g["repo"] for g in sources["github_watchlist"]] == [
        "vllm-project/vllm",
        "ggerganov/llama.cpp",
    ]
    assert sources["focus_topics"] == ["Sparse Attention", "WebGPU", "KV Cache"]

    # Verify enabled toggle respected by load_feeds()
    enabled_only = cfg_mod.load_feeds(include_disabled=False)
    assert len(enabled_only) == 1
    assert enabled_only[0]["name"] == "Creative Shaders Feed"

    # Verify existing watchlist.yaml keys (researchers, labs) were NOT wiped!
    raw_wl = yaml.safe_load((cfg_dir / "watchlist.yaml").read_text(encoding="utf-8"))
    assert raw_wl["researchers"] == ["karpathy", "tri_dao"]
    assert raw_wl["labs"] == ["openai", "deepmind"]
    assert len(raw_wl["github_watchlist"]) == 2

    # Verify settings.yaml focus topics updated
    assert load_settings().user_focus_topics == "Sparse Attention, WebGPU, KV Cache"


@pytest.mark.parametrize(
    "bad_payload",
    [
        {"rss_feeds": [{"name": "Loopback SSRF", "url": "http://127.0.0.1:8080/feed.xml", "track": "algorithmic"}]},
        {"rss_feeds": [{"name": "Cloud Metadata SSRF", "url": "http://169.254.169.254/latest", "track": "algorithmic"}]},
        {"rss_feeds": [{"name": "XSS Scheme", "url": "javascript:alert(1)", "track": "creative"}]},
        {"github_watchlist": [{"repo": "not-a-valid-slug", "label": "Bad", "track": "algorithmic"}]},
        {"github_watchlist": [{"repo": "../etc/passwd", "label": "Traversal", "track": "algorithmic"}]},
        {"github_watchlist": [{"repo": "owner/repo/extra", "label": "TooDeep", "track": "algorithmic"}]},
    ],
)
def test_custom_sources_api_rejects_ssrf_xss_and_malformed_slugs(
    client: TestClient,
    bad_payload: dict[str, Any],
) -> None:
    """POST /api/system/sources/custom must reject SSRF URLs, javascript: URLs, and invalid GitHub slugs with 422."""
    resp = client.post("/api/system/sources/custom", json=bad_payload)
    assert resp.status_code == 422, f"Expected 422 for {bad_payload!r}, got {resp.status_code}: {resp.text}"


# ==============================================================================
# 4. Feature #3: GitHub HTML Per-Run Cache (Zero Duplicate Outbound Requests)
# ==============================================================================


def test_github_html_cache_lookup_and_zero_duplicate_hydration(
    isolated_env: dict[str, Path],
    make_canonical_entity: Callable[..., Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cached GitHub HTML hydrates cover image with 0 outbound HTTP requests to github.com."""
    html_cache: dict[str, str] = {}
    repo_url = "https://github.com/fast-lab/cached-radar-demo"
    cover_url = "https://repository-images.githubusercontent.com/999999/cover-demo.png"
    sample_html = (
        f'<html><head><meta property="og:image" content="{cover_url}" /></head>'
        f'<body><article class="markdown-body"><p>Hello</p></article></body></html>'
    )

    cache_github_html(html_cache, repo_key="Fast-Lab/Cached-Radar-Demo", url=repo_url, html=sample_html)
    assert normalize_github_repo_key(repo_url) == "fast-lab/cached-radar-demo"
    assert lookup_github_html(html_cache, repo_key="fast-lab/cached-radar-demo") == sample_html
    assert lookup_github_html(html_cache, url="HTTPS://GITHUB.COM/fast-lab/cached-radar-demo/") == sample_html

    # Valid PNG header + >12 KB payload so hydrate_selected_thumbnails accepts it
    fake_png = b"\x89PNG\r\n\x1a\n" + (b"\x00\x01\x02\x03" * 4000)
    requested_urls: list[str] = []

    def _mock_handler(request: httpx.Request) -> httpx.Response:
        requested_urls.append(str(request.url))
        if str(request.url) == cover_url:
            return httpx.Response(200, content=fake_png, headers={"content-type": "image/png"})
        return httpx.Response(404)

    transport = httpx.MockTransport(_mock_handler)
    monkeypatch.setattr(
        runner_mod,
        "build_async_client",
        lambda settings, timeout=8.0, headers=None: httpx.AsyncClient(transport=transport),
    )
    monkeypatch.setattr(runner_mod, "is_safe_public_url", lambda u: True)
    monkeypatch.setattr(ingest_base_mod, "is_safe_public_url", lambda u: True)

    ent = make_canonical_entity(
        canonical_id="gh_cached_hydration_1",
        links={"github": repo_url},
        media_thumb_path=None,
    )

    hydrated = asyncio.run(
        runner_mod.hydrate_selected_thumbnails([ent], AppSettings(), html_cache=html_cache)
    )
    assert hydrated == 1
    assert ent.media_thumb_path is not None
    assert (isolated_env["thumbs_dir"] / ent.media_thumb_path).is_file()
    assert cover_url in requested_urls
    assert not any("github.com/" in u for u in requested_urls), (
        f"Expected 0 duplicate outbound requests to github.com, saw: {requested_urls}"
    )


# ==============================================================================
# 5. Feature #4: Single-Card On-Demand Deep Dive
# ==============================================================================


def test_deep_dive_zero_key_readme_extraction_and_cache_flow(
    client: TestClient,
    seed_canonical_item: Callable[..., dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GET miss -> POST zero-key fallback with README command extraction -> GET cache hit."""
    seed_canonical_item(
        canonical_id="dd_zero_key_1",
        links={"github": "https://github.com/fast-lab/flashkv-sparse"},
    )

    # 1. Cache miss
    r_miss = client.get("/api/items/dd_zero_key_1/deep-dive", params={"lang": "zh"})
    assert r_miss.status_code == 200
    miss_data = r_miss.json()
    assert miss_data["cached"] is False
    assert miss_data["content"] is None

    # 2. POST zero-key fallback with mocked README fetch containing shell commands
    fake_readme = (
        "# FlashKV-Sparse\n\n"
        "A fast Triton sparse attention kernel for 128K inference.\n\n"
        "```bash\n"
        "$ git clone https://github.com/fast-lab/flashkv-sparse.git\n"
        "pip install -e .\n"
        "python benchmark.py --seq-len 131072\n"
        "```\n"
    )

    def _readme_handler(request: httpx.Request) -> httpx.Response:
        if "raw.githubusercontent.com/fast-lab/flashkv-sparse" in str(request.url):
            return httpx.Response(200, text=fake_readme)
        return httpx.Response(404)

    monkeypatch.setattr(
        deep_dive_mod,
        "build_async_client",
        lambda settings, timeout=12.0, headers=None, target_url=None: httpx.AsyncClient(
            transport=httpx.MockTransport(_readme_handler)
        ),
    )
    monkeypatch.setattr(deep_dive_mod, "is_safe_public_url", lambda u: "127.0.0.1" not in str(u))

    r_gen = client.post("/api/items/dd_zero_key_1/deep-dive", json={"lang": "zh"})
    assert r_gen.status_code == 200, r_gen.text
    gen_data = r_gen.json()
    assert gen_data["model_used"] == "local-fallback"
    assert gen_data["est_cost_cny"] == 0.0
    content = gen_data["content"]
    assert content["verdict"]
    assert content["core_architecture"]
    assert len(content["key_innovations"]) >= 1
    assert len(content["limitations_and_risks"]) >= 1
    assert "git clone https://github.com/fast-lab/flashkv-sparse.git" in content["quick_start_commands"]
    assert "pip install -e ." in content["quick_start_commands"]

    # 3. Subsequent GET hits SQLite cache
    r_hit = client.get("/api/items/dd_zero_key_1/deep-dive", params={"lang": "zh"})
    assert r_hit.status_code == 200
    hit_data = r_hit.json()
    assert hit_data["cached"] is True
    assert hit_data["content"]["quick_start_commands"] == content["quick_start_commands"]


def test_deep_dive_llm_bilingual_ollama_zero_cost_and_ssrf_block(
    client: TestClient,
    write_settings: Callable[..., AppSettings],
    seed_canonical_item: Callable[..., dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Deep Dive supports mocked LLM in en/zh, charges 0.0 CNY on Ollama loopback, and blocks 127.0.0.1 web fetches."""
    write_settings(
        llm_provider="openai",
        openai_base_url="http://127.0.0.1:11434/v1",
        openai_model="qwen2.5:7b",
        openai_api_key="",
    )
    seed_canonical_item(
        canonical_id="dd_ollama_ssrf_1",
        links={
            "web": "http://127.0.0.1:9999/internal-secret",
            "demo": "http://169.254.169.254/latest/meta-data/",
        },
    )

    seen_urls: list[str] = []

    def _ollama_handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        if str(request.url) == "http://127.0.0.1:11434/v1/chat/completions":
            req_body = json.loads(request.content.decode("utf-8"))
            sys_msg = req_body["messages"][0]["content"]
            is_en = "magazine-grade English" in sys_msg
            llm_json = (
                {
                    "verdict": "Compact sparse attention kernel cutting long-context VRAM by 78%.",
                    "core_architecture": "Uses block-sparse routing paired with FP8 KV quantization.",
                    "key_innovations": ["Sublinear KV memory", "Triton fused kernel", "128K on 24GB GPU"],
                    "limitations_and_risks": ["Requires Ada/Hopper for native FP8", "Early API surface"],
                    "quick_start_commands": ["pip install flashkv-sparse"],
                    "recommended_for": "Inference Engineers",
                }
                if is_en
                else {
                    "verdict": "高效稀疏注意力内核，可将长上下文推理显存降低 78%。",
                    "core_architecture": "采用动态块级路由与 FP8 KV 量化融合算子。",
                    "key_innovations": ["亚线性显存开销", "开源 Triton 内核", "单卡 24GB 跑 128K"],
                    "limitations_and_risks": ["需较新 GPU 支持原生 FP8", "接口仍在演进"],
                    "quick_start_commands": ["pip install flashkv-sparse"],
                    "recommended_for": "大模型推理工程师",
                }
            )
            return httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": json.dumps(llm_json, ensure_ascii=False)}}],
                    "usage": {"prompt_tokens": 900, "completion_tokens": 240},
                },
            )
        return httpx.Response(404)

    monkeypatch.setattr(
        deep_dive_mod,
        "build_async_client",
        lambda settings, timeout=12.0, headers=None, target_url=None: httpx.AsyncClient(
            transport=httpx.MockTransport(_ollama_handler)
        ),
    )

    # English deep dive
    r_en = client.post("/api/items/dd_ollama_ssrf_1/deep-dive", json={"lang": "en"})
    assert r_en.status_code == 200, r_en.text
    en_data = r_en.json()
    assert en_data["lang"] == "en"
    assert en_data["model_used"] == "qwen2.5:7b"
    assert en_data["est_cost_cny"] == 0.0
    assert "VRAM" in en_data["content"]["verdict"]

    # Chinese deep dive
    r_zh = client.post("/api/items/dd_ollama_ssrf_1/deep-dive", json={"lang": "zh"})
    assert r_zh.status_code == 200, r_zh.text
    zh_data = r_zh.json()
    assert zh_data["lang"] == "zh"
    assert zh_data["est_cost_cny"] == 0.0
    assert "显存" in zh_data["content"]["verdict"]

    # SSRF guard: internal web/demo links must NEVER have been fetched!
    assert not any("127.0.0.1:9999" in u for u in seen_urls), f"SSRF leak! Requested: {seen_urls}"
    assert not any("169.254.169.254" in u for u in seen_urls), f"SSRF leak! Requested: {seen_urls}"


# ==============================================================================
# 6. Feature #6: Instant Retranslate Today (Preserves Actions, Scores, Thumbs, FTS5)
# ==============================================================================


def test_retranslate_in_place_preserves_user_actions_scores_thumbs_and_fts5(
    client: TestClient,
    repo: Repository,
    write_settings: Callable[..., AppSettings],
    seed_canonical_item: Callable[..., dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """POST /api/digest/retranslate updates localized fields to en/zh while preserving actions, scores, thumbs, FTS5."""
    write_settings(
        llm_provider="openai",
        openai_base_url="http://127.0.0.1:11434/v1",
        openai_model="qwen2.5:7b",
        openai_api_key="",
    )

    seed_canonical_item(
        digest_date="2026-12-30",
        canonical_id="retrans_item_1",
        primary_title="FlashKV-Sparse: Sublinear KV-Cache CUDA Kernel",
        title_zh="FlashKV-Sparse：长上下文显存直降 78% 的稀疏注意力内核",
        media_thumb_path="flashkv_cover.png",
        score_final=88.5,
        score_velocity=90.0,
        score_pedigree=86.0,
        score_resonance=72.0,
        score_novelty=92.0,
    )
    repo.update_user_action(
        "retrans_item_1",
        {
            "is_bookmarked": True,
            "is_read": True,
            "repro_status": "reproduced",
            "user_note": "Keep this exact personal note intact!",
        },
    )

    def _mock_llm(request: httpx.Request) -> httpx.Response:
        req_body = json.loads(request.content.decode("utf-8"))
        sys_msg = req_body["messages"][0]["content"]
        is_en = "magazine-grade English" in sys_msg
        item_payload = (
            {
                "canonical_id": "retrans_item_1",
                "title_display": "FlashKV-Sparse: 78% Lower KV-Cache Memory via Triton",
                "one_liner": "QuantumSparseAlpha kernel trims long-context inference memory by 78%.",
                "why_it_matters": [
                    "Sublinear KV-cache compression with minimal perplexity drift",
                    "Open Triton implementation runnable on a single 24GB GPU",
                    "Strong 128K context throughput speedup",
                ],
                "mechanism_note": "Block-sparse dynamic routing paired with FP8 KV quantization.",
                "sub_tags": ["Inference", "CUDA Kernel"],
            }
            if is_en
            else {
                "canonical_id": "retrans_item_1",
                "title_display": "FlashKV-Sparse：基于 Triton 降显存 78% 的稀疏内核",
                "one_liner": "星云稀疏内核将长上下文推理显存直降 78%。",
                "why_it_matters": [
                    "亚线性 KV 缓存压缩算法",
                    "单卡 24GB 可复现 128K 推理",
                    "开源 Triton 内核与评测脚本",
                ],
                "mechanism_note": "动态块级稀疏路由结合 FP8 KV 量化。",
                "sub_tags": ["推理加速", "CUDA内核"],
            }
        )
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": json.dumps({"items": [item_payload]}, ensure_ascii=False)}}],
                "usage": {"prompt_tokens": 350, "completion_tokens": 180},
            },
        )

    monkeypatch.setattr(
        retranslate_mod,
        "build_async_client",
        lambda settings, timeout=60.0, headers=None, target_url=None: httpx.AsyncClient(
            transport=httpx.MockTransport(_mock_llm)
        ),
    )

    # 1. Retranslate to English
    r_en = client.post("/api/digest/retranslate", json={"date": "2026-12-30", "target_lang": "en"})
    assert r_en.status_code == 200, r_en.text
    en_res = r_en.json()
    assert en_res["updated_count"] == 1
    assert en_res["target_lang"] == "en"
    assert en_res["est_cost_cny"] == 0.0
    en_item = en_res["items"][0]
    assert en_item["title_zh"] == "FlashKV-Sparse: 78% Lower KV-Cache Memory via Triton"
    assert "QuantumSparseAlpha" in en_item["one_liner"]
    assert en_item["media_thumb_url"] == "/media/thumbs/flashkv_cover.png"
    assert en_item["scores"]["final"] == 88.5
    assert en_item["user_action"]["is_bookmarked"] is True
    assert en_item["user_action"]["is_read"] is True
    assert en_item["user_action"]["repro_status"] == "reproduced"
    assert en_item["user_action"]["user_note"] == "Keep this exact personal note intact!"

    # Verify FTS5 index updated for new English text
    r_fts_en = client.get("/api/digest", params={"date": "2026-12-30", "q": "QuantumSparseAlpha"})
    assert r_fts_en.status_code == 200
    assert len(r_fts_en.json()["items"]) == 1

    # 2. Retranslate back to Chinese
    r_zh = client.post("/api/digest/retranslate", json={"date": "2026-12-30", "target_lang": "zh"})
    assert r_zh.status_code == 200, r_zh.text
    zh_res = r_zh.json()
    assert zh_res["updated_count"] == 1
    zh_item = zh_res["items"][0]
    assert "星云稀疏内核" in zh_item["one_liner"]
    assert zh_item["media_thumb_url"] == "/media/thumbs/flashkv_cover.png"
    assert zh_item["scores"]["final"] == 88.5
    assert zh_item["user_action"]["is_bookmarked"] is True
    assert zh_item["user_action"]["repro_status"] == "reproduced"
    assert zh_item["user_action"]["user_note"] == "Keep this exact personal note intact!"

    # Verify FTS5 index updated for new Chinese text
    r_fts_zh = client.get("/api/digest", params={"date": "2026-12-30", "q": "星云稀疏内核"})
    assert r_fts_zh.status_code == 200
    assert len(r_fts_zh.json()["items"]) == 1


# ==============================================================================
# 7. Feature #8: In-App Update Check
# ==============================================================================


def test_parse_semver_variants() -> None:
    assert routes_system_mod._parse_semver("v0.2.0") == (0, 2, 0)
    assert routes_system_mod._parse_semver("0.1.1") == (0, 1, 1)
    assert routes_system_mod._parse_semver("v1.12.3-beta.1") == (1, 12, 3)
    assert routes_system_mod._parse_semver("v2.0") == (2, 0, 0)
    assert routes_system_mod._parse_semver("") == (0, 0, 0)
    assert routes_system_mod._parse_semver("v0.3.0") > routes_system_mod._parse_semver("0.2.0")


def test_update_check_newer_same_cache_and_offline_fallback(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GET /api/system/update-check handles newer release, 6h cache hit, same/older release, and offline fallback."""
    routes_system_mod._UPDATE_CHECK_CACHE["expires_at"] = 0.0
    routes_system_mod._UPDATE_CHECK_CACHE["payload"] = None

    call_count = 0
    mode = {"state": "newer"}

    def _github_release_handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        if mode["state"] == "newer":
            return httpx.Response(
                200,
                json={
                    "tag_name": "v0.9.0",
                    "name": "AI Pulse v0.9.0",
                    "html_url": "https://github.com/Frankjies/AI-Pulse/releases/tag/v0.9.0",
                },
            )
        if mode["state"] == "same":
            return httpx.Response(
                200,
                json={
                    "tag_name": f"v{cfg_mod.APP_VERSION}",
                    "name": f"AI Pulse v{cfg_mod.APP_VERSION}",
                    "html_url": f"https://github.com/Frankjies/AI-Pulse/releases/tag/v{cfg_mod.APP_VERSION}",
                },
            )
        raise httpx.ConnectError("Network unreachable", request=request)

    monkeypatch.setattr(
        ingest_base_mod,
        "build_async_client",
        lambda settings, timeout=4.0, headers=None, target_url=None: httpx.AsyncClient(
            transport=httpx.MockTransport(_github_release_handler)
        ),
    )

    # 1. Newer release detected
    r1 = client.get("/api/system/update-check")
    assert r1.status_code == 200
    d1 = r1.json()
    assert d1["has_update"] is True
    assert d1["latest_version"] == "0.9.0"
    assert d1["offline"] is False
    assert call_count == 1

    # 2. Second request within 6h hits in-memory cache (no new HTTP call)
    r2 = client.get("/api/system/update-check")
    assert r2.status_code == 200
    assert r2.json()["has_update"] is True
    assert call_count == 1

    # 3. Same version with force=true -> has_update=False
    mode["state"] = "same"
    r3 = client.get("/api/system/update-check", params={"force": "true"})
    assert r3.status_code == 200
    d3 = r3.json()
    assert d3["has_update"] is False
    assert d3["offline"] is False
    assert call_count == 2

    # 4. Offline / network error -> graceful HTTP 200 with offline=True, has_update=False
    mode["state"] = "offline"
    r4 = client.get("/api/system/update-check", params={"force": "true"})
    assert r4.status_code == 200
    d4 = r4.json()
    assert d4["offline"] is True
    assert d4["has_update"] is False
    assert d4["latest_version"] is None

    # Clean up shared module cache so other tests stay isolated
    routes_system_mod._UPDATE_CHECK_CACHE["expires_at"] = 0.0
    routes_system_mod._UPDATE_CHECK_CACHE["payload"] = None


# ==============================================================================
# 8. Frontend v0.2 DOM Hooks Verification
# ==============================================================================


def test_v02_frontend_dom_hooks_present() -> None:
    """All required v0.2 UI element hooks must exist in backend/static/index.html."""
    html = INDEX_HTML_PATH.read_text(encoding="utf-8")
    required_ids = (
        "drawerDeepDiveSection",
        "btnDrawerDeepDive",
        "btnDeepDiveSaveNotes",
        "btnRetranslateDigest",
        "customSourcesCard",
        "updateBadgeLink",
        "dpapiShieldBadge",
    )
    for dom_id in required_ids:
        assert f'id="{dom_id}"' in html, f"Missing required v0.2 DOM hook id={dom_id!r} in index.html"


# ==============================================================================
# 9. DeepSeek & Stage-2 Resilience: Progress Callbacks, Circuit Breakers & CN Direct Fallback
# ==============================================================================


def test_stage2_live_progress_callbacks_monotonic_72_to_89(
    make_canonical_entity: Callable[..., Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """on_progress advances monotonically from 72 through 89 across Pass-1 triage (15/batch) and Pass-2 synthesis."""
    import backend.pipeline.scorer_stage2 as s2_mod

    candidates = [
        make_canonical_entity(
            canonical_id=f"ds_prog_{i:02d}",
            primary_title=f"DeepSeek Candidate {i}",
            score_velocity=55.0 + (i % 35),
            score_pedigree=65.0,
            score_resonance=45.0,
        )
        for i in range(40)
    ]
    settings = AppSettings(
        llm_provider="openai",
        openai_base_url="https://api.deepseek.com/v1",
        openai_model="deepseek-chat",
        openai_api_key="sk-deepseek-progress-test-1234",
        daily_limit=16,
    )

    triage_sizes: list[int] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        sys_txt = body["messages"][0]["content"]
        user_txt = body["messages"][1]["content"]
        arr_start = user_txt.index("\n[") + 1
        batch_items = json.loads(user_txt[arr_start:])

        if "初筛评委" in sys_txt:
            assert body.get("max_tokens") == 1200
            triage_sizes.append(len(batch_items))
            out = [
                {
                    "canonical_id": it["canonical_id"],
                    "track": "algorithmic",
                    "algorithmic_depth": 8.2,
                    "creative_fun_factor": 7.1,
                    "slop_penalty": 0.0,
                }
                for it in batch_items
            ]
            return httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": json.dumps({"items": out})}}],
                    "usage": {"prompt_tokens": 180, "completion_tokens": 90},
                },
            )
        assert body.get("max_tokens") == 3200
        out = [
            {
                "canonical_id": it["canonical_id"],
                "title_zh": f"深度精编：{it['canonical_id']}",
                "one_liner": "通过 DeepSeek 深度精编生成的一句话看点。",
                "why_it_matters": ["亮点一", "亮点二", "亮点三"],
                "mechanism_note": "采用稀疏注意力与动态路由机制。",
                "track": "algorithmic",
                "sub_tags": ["推理加速"],
                "repro_difficulty": 2,
                "repro_note": "单卡可复现",
                "read_time_min": 3,
                "art_seed": "kernel",
                "algorithmic_depth": 8.5,
                "creative_fun_factor": 7.4,
                "slop_penalty": 0.0,
            }
            for it in batch_items
        ]
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": json.dumps({"items": out}, ensure_ascii=False)}}],
                "usage": {"prompt_tokens": 420, "completion_tokens": 260},
            },
        )

    monkeypatch.setattr(
        s2_mod,
        "build_async_client",
        lambda s, timeout=45.0, headers=None, target_url=None: httpx.AsyncClient(
            transport=httpx.MockTransport(_handler), timeout=timeout
        ),
    )

    events: list[tuple[int, str]] = []
    metrics = asyncio.run(
        s2_mod.run_stage2_scoring(
            candidates,
            settings=settings,
            batch_size=5,
            on_progress=lambda pct, label: events.append((pct, label)),
        )
    )

    assert sorted(triage_sizes, reverse=True) == [15, 15, 10]
    assert metrics.warning_message == ""
    assert metrics.batches_ok == 6
    assert len(events) >= 9
    pcts = [p for p, _ in events]
    assert pcts[0] == 72
    assert pcts[-1] == 89
    assert pcts == sorted(pcts), f"Progress must be monotonically non-decreasing, got {pcts}"
    assert any("初筛候选" in lbl and "deepseek-chat" in lbl for _, lbl in events)
    assert any("深度精编精选" in lbl and "deepseek-chat" in lbl for _, lbl in events)


def test_stage2_fatal_402_trips_circuit_breaker_immediately(
    make_canonical_entity: Callable[..., Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """DeepSeek HTTP 402 (Insufficient Balance) trips the circuit breaker immediately and falls back cleanly."""
    import backend.pipeline.scorer_stage2 as s2_mod

    # 90 candidates -> 6 Pass-1 triage batches + 6 Pass-2 synthesis batches = 12 batches without circuit breaker
    candidates = [
        make_canonical_entity(
            canonical_id=f"ds_402_{i:02d}",
            primary_title=f"Candidate Project {i}",
        )
        for i in range(90)
    ]
    settings = AppSettings(
        llm_provider="openai",
        openai_base_url="https://api.deepseek.com/v1",
        openai_model="deepseek-chat",
        openai_api_key="sk-deepseek-empty-balance-402",
        daily_limit=16,
    )

    http_calls = {"count": 0}

    def _handler_402(request: httpx.Request) -> httpx.Response:
        http_calls["count"] += 1
        return httpx.Response(402, json={"error": {"message": "Insufficient Balance"}})

    monkeypatch.setattr(
        s2_mod,
        "build_async_client",
        lambda s, timeout=45.0, headers=None, target_url=None: httpx.AsyncClient(
            transport=httpx.MockTransport(_handler_402), timeout=timeout
        ),
    )

    metrics = asyncio.run(s2_mod.run_stage2_scoring(candidates, settings=settings, batch_size=5))

    # Must short-circuit at or below concurrency cap (Semaphore(4)) instead of firing all 12 batches!
    assert http_calls["count"] <= 4, f"Expected <= 4 HTTP calls after 402 circuit break, got {http_calls['count']}"
    assert "402" in metrics.warning_message
    assert metrics.model_used == "local-heuristic-fallback"
    assert metrics.batches_ok == 0
    assert all(c.title_zh and c.one_liner and c.score_final > 0.0 for c in candidates)


def test_stage2_three_consecutive_read_timeouts_trip_circuit_breaker(
    make_canonical_entity: Callable[..., Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """3 consecutive httpx.ReadTimeout failures trip the circuit breaker and short-circuit remaining batches."""
    import backend.pipeline.scorer_stage2 as s2_mod

    # 30 candidates -> 6 Pass-2 batches of 5 (no Pass-1 triage so each batch is 5 items)
    # Use a non-CN host without proxy so direct fallback is not triggered
    candidates = [
        make_canonical_entity(
            canonical_id=f"timeout_cand_{i:02d}",
            primary_title=f"Timeout Candidate {i}",
        )
        for i in range(30)
    ]
    settings = AppSettings(
        llm_provider="openai",
        openai_base_url="https://api.openai.com/v1",
        openai_model="gpt-4o-mini",
        openai_api_key="sk-timeout-breaker-test-999",
    )

    http_calls = {"count": 0}

    def _timeout_handler(request: httpx.Request) -> httpx.Response:
        http_calls["count"] += 1
        raise httpx.ReadTimeout("Timed out waiting for response", request=request)

    monkeypatch.setattr(
        s2_mod,
        "build_async_client",
        lambda s, timeout=45.0, headers=None, target_url=None: httpx.AsyncClient(
            transport=httpx.MockTransport(_timeout_handler), timeout=timeout
        ),
    )

    # Also patch asyncio.sleep to zero in case anything sleeps
    async def _no_sleep(_delay: float) -> None:
        return None

    monkeypatch.setattr(asyncio, "sleep", _no_sleep)

    metrics = asyncio.run(s2_mod.run_stage2_scoring(candidates, settings=settings, batch_size=5))

    # 6 batches total, Semaphore(4): first 3-4 fail with ReadTimeout (1 call each, no ReadTimeout double-retry),
    # remaining batches short-circuit with 0 HTTP calls!
    assert http_calls["count"] <= 4, f"Expected <= 4 HTTP calls after 3-strike timeout breaker, got {http_calls['count']}"
    assert metrics.batches_ok == 0
    assert metrics.batches_fallback == 6
    assert metrics.model_used == "local-heuristic-fallback"
    assert "3" in metrics.warning_message
    assert all(c.llm_model_used == "local-heuristic-fallback" and c.title_zh for c in candidates)


def test_stage2_deepseek_proxy_connect_error_falls_back_to_direct_connect(
    client: TestClient,
    write_settings: Callable[..., AppSettings],
    make_canonical_entity: Callable[..., Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When proxy fails with ConnectError on api.deepseek.com, Stage 2 and /api/system/test-llm retry direct and succeed."""
    import backend.pipeline.scorer_stage2 as s2_mod

    settings = write_settings(
        llm_provider="openai",
        openai_base_url="https://api.deepseek.com/v1",
        openai_model="deepseek-chat",
        openai_api_key="sk-deepseek-direct-fallback-test",
        proxy_url="http://127.0.0.1:7897",
    )
    ent = make_canonical_entity(canonical_id="ds_direct_1", primary_title="DirectFallback Kernel")

    proxied_calls = {"count": 0}
    direct_calls = {"count": 0}

    def _proxied_fail_handler(request: httpx.Request) -> httpx.Response:
        proxied_calls["count"] += 1
        raise httpx.ConnectError("Proxy connection failed", request=request)

    def _direct_ok_handler(request: httpx.Request) -> httpx.Response:
        direct_calls["count"] += 1
        body = json.loads(request.content.decode("utf-8"))
        # Distinguish test-llm tiny ping vs Stage-2 synthesis
        if body.get("max_tokens") == 16:
            return httpx.Response(
                200,
                json={"choices": [{"message": {"content": "OK"}}]},
            )
        eval_payload = {
            "items": [
                {
                    "canonical_id": "ds_direct_1",
                    "title_zh": "直连兜底成功：DeepSeek 高速精评",
                    "one_liner": "代理故障时自动切换直连 DeepSeek API 并成功返回。",
                    "why_it_matters": ["绕过失效代理", "稳定直连", "自动恢复"],
                    "mechanism_note": "检测国内 LLM 域名后在代理失败时自动使用 trust_env=False 直连重试。",
                    "track": "algorithmic",
                    "sub_tags": ["高可用"],
                    "repro_difficulty": 1,
                    "repro_note": "开箱即用",
                    "read_time_min": 2,
                    "art_seed": "kernel",
                    "algorithmic_depth": 8.6,
                    "creative_fun_factor": 7.5,
                    "slop_penalty": 0.0,
                }
            ]
        }
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": json.dumps(eval_payload, ensure_ascii=False)}}],
                "usage": {"prompt_tokens": 210, "completion_tokens": 140},
            },
        )

    monkeypatch.setattr(
        s2_mod,
        "build_async_client",
        lambda s, timeout=45.0, headers=None, target_url=None: httpx.AsyncClient(
            transport=httpx.MockTransport(_proxied_fail_handler), timeout=timeout
        ),
    )
    monkeypatch.setattr(
        s2_mod,
        "_build_direct_async_client",
        lambda timeout=45.0: httpx.AsyncClient(
            transport=httpx.MockTransport(_direct_ok_handler), timeout=timeout, trust_env=False
        ),
    )

    # 1. Stage-2 scoring automatically falls back to direct connection and succeeds
    metrics = asyncio.run(s2_mod.run_stage2_scoring([ent], settings=settings))
    assert proxied_calls["count"] == 1
    assert direct_calls["count"] == 1
    assert metrics.batches_ok == 1
    assert metrics.warning_message == ""
    assert ent.title_zh == "直连兜底成功：DeepSeek 高速精评"
    assert ent.llm_model_used == "deepseek-chat"

    # 2. /api/system/test-llm also falls back to direct connection and succeeds
    monkeypatch.setattr(
        ingest_base_mod,
        "build_async_client",
        lambda s, timeout=20.0, headers=None, target_url=None: httpx.AsyncClient(
            transport=httpx.MockTransport(_proxied_fail_handler), timeout=timeout
        ),
    )
    monkeypatch.setattr(
        routes_system_mod,
        "_build_direct_async_client",
        lambda timeout=20.0: httpx.AsyncClient(
            transport=httpx.MockTransport(_direct_ok_handler), timeout=timeout, trust_env=False
        ),
    )
    r_test = client.post("/api/system/test-llm")
    assert r_test.status_code == 200
    t_data = r_test.json()
    assert t_data["ok"] is True
    assert t_data["direct_fallback"] is True
    assert t_data["reply"] == "OK"
    assert proxied_calls["count"] == 2
    assert direct_calls["count"] == 2


# ==============================================================================
# 10. v0.2.2 Desktop Polish & Upgraded In-App Update UX
# ==============================================================================


def test_hex_to_colorref_bgr_conversion() -> None:
    """_hex_to_colorref converts #RRGGBB into exact Win32 COLORREF (0x00BBGGRR) integers."""
    from backend.desktop.tray import _hex_to_colorref

    # Dark Obsidian Ink #0A0B0F -> B=0x0F, G=0x0B, R=0x0A -> 0x000F0B0A
    assert _hex_to_colorref("#0A0B0F") == 0x000F0B0A
    # Light Warm Ivory Print #F5F1E8 -> B=0xE8, G=0xF1, R=0xF5 -> 0x00E8F1F5
    assert _hex_to_colorref("#F5F1E8") == 0x00E8F1F5
    # Additional titlebar text/border colors & bare hex without '#'
    assert _hex_to_colorref("#ECEFF4") == 0x00F4EFEC
    assert _hex_to_colorref("1A1917") == 0x0017191A
    with pytest.raises(ValueError):
        _hex_to_colorref("#FFF")


def test_window_theme_endpoint_accepts_dark_light_and_rejects_invalid(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """POST /api/system/window-theme accepts dark/light with HTTP 200 and rejects invalid values with HTTP 422."""
    seen_calls: list[tuple[str, int]] = []

    def _fake_apply(theme: str = "dark", window_title: str | None = None, retries: int = 1) -> bool:
        seen_calls.append((theme, retries))
        return True

    monkeypatch.setattr(routes_system_mod, "apply_windows_titlebar_theme", _fake_apply)

    r_dark = client.post("/api/system/window-theme", json={"theme": "dark"})
    assert r_dark.status_code == 200
    assert r_dark.json() == {"ok": True, "theme": "dark", "applied": True}

    r_light = client.post("/api/system/window-theme", json={"theme": "light"})
    assert r_light.status_code == 200
    assert r_light.json() == {"ok": True, "theme": "light", "applied": True}

    assert seen_calls == [("dark", 1), ("light", 1)]

    # Invalid theme rejected by Pydantic Literal["dark", "light"]
    r_bad = client.post("/api/system/window-theme", json={"theme": "blue"})
    assert r_bad.status_code == 422


def test_update_check_uses_10s_timeout_and_force_bypasses_cache(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GET /api/system/update-check uses a 10.0s timeout, keeps offline uncached, and ?force=true bypasses cache."""
    assert cfg_mod.APP_VERSION == "0.2.2"
    assert routes_system_mod._UPDATE_CHECK_TIMEOUT_SECONDS == 10.0

    routes_system_mod._UPDATE_CHECK_CACHE["expires_at"] = 0.0
    routes_system_mod._UPDATE_CHECK_CACHE["payload"] = None

    observed_timeouts: list[float] = []
    call_idx = {"n": 0}

    def _handler(request: httpx.Request) -> httpx.Response:
        call_idx["n"] += 1
        if call_idx["n"] == 1:
            raise httpx.ConnectTimeout("Slow network", request=request)
        if call_idx["n"] == 2:
            return httpx.Response(
                200,
                json={
                    "tag_name": "v0.2.2",
                    "name": "AI Pulse v0.2.2",
                    "html_url": "https://github.com/Frankjies/AI-Pulse/releases/tag/v0.2.2",
                },
            )
        return httpx.Response(
            200,
            json={
                "tag_name": "v0.3.0",
                "name": "AI Pulse v0.3.0",
                "html_url": "https://github.com/Frankjies/AI-Pulse/releases/tag/v0.3.0",
            },
        )

    def _fake_client(settings: Any, timeout: float = 10.0, headers: Any = None, target_url: Any = None):
        observed_timeouts.append(float(timeout))
        return httpx.AsyncClient(transport=httpx.MockTransport(_handler))

    monkeypatch.setattr(ingest_base_mod, "build_async_client", _fake_client)

    # 1. Offline failure is NOT cached
    r_offline = client.get("/api/system/update-check")
    assert r_offline.status_code == 200
    assert r_offline.json()["offline"] is True
    assert observed_timeouts == [10.0]

    # 2. Immediate retry hits GitHub again (proving offline wasn't cached) and caches v0.2.2
    r_ok = client.get("/api/system/update-check")
    assert r_ok.status_code == 200
    assert r_ok.json()["offline"] is False
    assert r_ok.json()["has_update"] is False
    assert observed_timeouts == [10.0, 10.0]

    # 3. Cached call makes 0 outbound requests
    r_cached = client.get("/api/system/update-check")
    assert r_cached.status_code == 200
    assert r_cached.json()["has_update"] is False
    assert len(observed_timeouts) == 2

    # 4. ?force=true bypasses cache and sees v0.3.0
    r_forced = client.get("/api/system/update-check", params={"force": "true"})
    assert r_forced.status_code == 200
    d_forced = r_forced.json()
    assert d_forced["has_update"] is True
    assert d_forced["latest_version"] == "0.3.0"
    assert observed_timeouts == [10.0, 10.0, 10.0]

    routes_system_mod._UPDATE_CHECK_CACHE["expires_at"] = 0.0
    routes_system_mod._UPDATE_CHECK_CACHE["payload"] = None


def test_v022_frontend_update_and_window_theme_hooks_present() -> None:
    """All v0.2.2 native titlebar theme sync and Settings update UI hooks must exist in index.html."""
    html = INDEX_HTML_PATH.read_text(encoding="utf-8")
    for dom_id in (
        "appUpdateCard",
        "btnCheckUpdates",
        "settingsCurrentVersion",
        "settingsUpdateStatus",
        "settingsUpdateDownloadLink",
    ):
        assert f'id="{dom_id}"' in html, f"Missing required v0.2.2 DOM hook id={dom_id!r} in index.html"

    for marker in (
        "syncNativeWindowTheme",
        "/api/system/window-theme",
        "/api/system/update-check?force=true",
        "ai_pulse_notified_ver",
        "30 * 60 * 1000",
    ):
        assert marker in html, f"Missing required v0.2.2 frontend marker {marker!r} in index.html"


# ==============================================================================
# 11. First-Time Spotlight Guided Tour Verification
# ==============================================================================


def test_spotlight_guided_tour_dom_placement_persistence_and_bilingual_replay_hint() -> None:
    """Verify Spotlight Tour DOM hooks, Settings-only replay button placement, persistence key, and bilingual Step 7 replay hint."""
    import re

    html = INDEX_HTML_PATH.read_text(encoding="utf-8")

    # 1. Core tour DOM elements & replay trigger exist
    for dom_id in ("tourBackdrop", "tourSpotlight", "tourPopover", "btnReplayTour"):
        assert f'id="{dom_id}"' in html, f"Missing required guided tour DOM hook id={dom_id!r}"

    # 2. Persistence key exists
    assert "ai_pulse_tour_done_v1" in html, "Missing localStorage persistence key 'ai_pulse_tour_done_v1'"

    # 3. #btnReplayTour MUST live strictly inside #view-sources (NEVER in .topbar, .sidebar, or #view-daily)
    assert html.count('id="btnReplayTour"') == 1, "Expected exactly one #btnReplayTour element"
    sidebar_match = re.search(r'<aside class="sidebar".*?</aside>', html, re.S)
    topbar_match = re.search(r'<header class="topbar">.*?</header>', html, re.S)
    daily_match = re.search(r'<section class="view-panel active" id="view-daily">.*?</section>', html, re.S)
    sources_match = re.search(r'<section class="view-panel" id="view-sources">.*?</section>', html, re.S)
    assert sidebar_match and topbar_match and daily_match and sources_match

    assert 'id="btnReplayTour"' not in sidebar_match.group(0), "#btnReplayTour must NOT be inside .sidebar"
    assert 'id="btnReplayTour"' not in topbar_match.group(0), "#btnReplayTour must NOT be inside .topbar"
    assert 'id="btnReplayTour"' not in daily_match.group(0), "#btnReplayTour must NOT be inside #view-daily"
    assert 'id="btnReplayTour"' in sources_match.group(0), "#btnReplayTour MUST live inside #view-sources"

    # 4. Final tour step (Step 8) targets #btnReplayTour inside Settings & explicitly tells the user how to replay
    assert "selector: '#btnReplayTour', view: 'sources'" in html, (
        "Final tour step must navigate to Settings ('sources') and spotlight #btnReplayTour directly"
    )
    zh_step8 = re.search(r"'tour\.step8Desc':\s*'([^']+)'", html)
    assert zh_step8, "Missing zh tour.step8Desc string"
    zh_desc = zh_step8.group(1)
    assert "重看新手教程" in zh_desc and "设置" in zh_desc, (
        f"Chinese Step 8 must mention Settings & Replay button, got: {zh_desc!r}"
    )

    en_block_start = html.index("\n        en: {")
    en_block_end = html.index("\n      };", en_block_start)
    en_block = html[en_block_start:en_block_end]
    en_step8 = re.search(r"'tour\.step8Desc':\s*'([^']+)'", en_block)
    assert en_step8, "Missing en tour.step8Desc string"
    en_desc = en_step8.group(1)
    assert "Replay Guided Tour" in en_desc and "Settings" in en_desc, (
        f"English Step 8 must mention Settings & Replay Guided Tour button, got: {en_desc!r}"
    )

    # 5. Zero stray CJK characters in newly added en tour strings
    for key in (
        "settings.replayTourBtn",
        "tour.stepCounter",
        "tour.skipBtn",
        "tour.prevBtn",
        "tour.nextBtn",
        "tour.finishBtn",
        "tour.step1Title",
        "tour.step1Desc",
        "tour.step2Title",
        "tour.step2Desc",
        "tour.step3Title",
        "tour.step3Desc",
        "tour.step4Title",
        "tour.step4Desc",
        "tour.step5Title",
        "tour.step5Desc",
        "tour.step6Title",
        "tour.step6Desc",
        "tour.step7Title",
        "tour.step7Desc",
        "tour.step8Title",
        "tour.step8Desc",
    ):
        m = re.search(rf"'{re.escape(key)}':\s*'([^']+)'", en_block)
        assert m, f"Missing I18N.en key {key!r}"
        assert not re.search(r"[\u4e00-\u9fff]", m.group(1)), (
            f"Found stray CJK character in I18N.en[{key!r}]: {m.group(1)!r}"
        )
