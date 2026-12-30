"""Isolated pytest suite for Weekly AI Digest (每周 AI 简报), Monday auto-refresh, and FastAPI routes."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

import httpx
import pytest
from fastapi.testclient import TestClient

import backend.pipeline.weekly as weekly_mod
from backend.config import AppSettings
from backend.pipeline.weekly import (
    generate_weekly_digest,
    get_iso_week_bounds,
    maybe_auto_refresh_monday_weekly,
    next_monday_refresh_str,
    should_run_scheduled_monday_check,
)
from backend.storage.repository import Repository, today_date_str


# ==============================================================================
# 1. ISO Monday Week Bounds & Next Monday Refresh Helpers
# ==============================================================================


def test_iso_week_bounds_and_next_monday_refresh() -> None:
    tz8 = timezone(timedelta(hours=8))

    # Wednesday 2026-12-30 -> ISO week 2026-W53 (Mon 2026-12-28 .. Sun 2027-01-03)
    wed = datetime(2026, 12, 30, 9, 55, tzinfo=tz8)
    assert get_iso_week_bounds(wed) == ("2026-W53", "2026-12-28", "2027-01-03")
    assert next_monday_refresh_str("07:30", now=wed) == "2027-01-04（周一）07:30"
    assert should_run_scheduled_monday_check(wed, "07:30") is False

    # Monday 2026-12-28 before 07:30 -> next refresh is TODAY 07:30
    mon_early = datetime(2026, 12, 28, 6, 45, tzinfo=tz8)
    assert get_iso_week_bounds(mon_early) == ("2026-W53", "2026-12-28", "2027-01-03")
    assert next_monday_refresh_str("07:30", now=mon_early) == "2026-12-28（周一）07:30"
    assert should_run_scheduled_monday_check(mon_early, "07:30") is False

    # Monday 2026-12-28 at/after 07:30 -> next refresh is next Monday 2027-01-04
    mon_after = datetime(2026, 12, 28, 7, 30, tzinfo=tz8)
    assert next_monday_refresh_str("07:30", now=mon_after) == "2027-01-04（周一）07:30"
    assert should_run_scheduled_monday_check(mon_after, "07:30") is True

    # Sunday 2027-01-03 -> still belongs to 2026-W53, next Monday is 2027-01-04
    sun = datetime(2027, 1, 3, 22, 0, tzinfo=tz8)
    assert get_iso_week_bounds(sun) == ("2026-W53", "2026-12-28", "2027-01-03")
    assert next_monday_refresh_str("08:15", now=sun) == "2027-01-04（周一）08:15"
    assert should_run_scheduled_monday_check(sun, "08:15") is False


# ==============================================================================
# 2. Repository Helpers: Recent Items, Weekly Stats, Hydration & Markdown Export
# ==============================================================================


def _seed_weekly_corpus(
    repo: Repository,
    seed_canonical_item: Callable[..., dict[str, Any]],
) -> list[str]:
    today = today_date_str()
    yesterday = (datetime.now().astimezone() - timedelta(days=1)).strftime("%Y-%m-%d")

    repo.upsert_raw_items(
        [
            {
                "source_type": "github",
                "source_item_id": f"org/repo-{i}",
                "url": f"https://github.com/org/repo-{i}",
                "canonical_url": f"https://github.com/org/repo-{i}",
                "title": f"Repo {i}",
                "summary_raw": f"Summary {i}",
                "author": "org",
                "author_handle": "org",
                "published_at": f"{today}T06:00:00+00:00",
                "fetched_at": f"{today}T07:00:00+00:00",
                "metrics_json": "{}",
                "extracted_keys": "[]",
                "canonical_id": f"cid_{i}",
            }
            for i in range(1, 13)
        ]
    )

    specs = [
        ("cid_1", today, "algorithmic", 94.0, 3, 420, ["推理加速", "CUDA内核"], True),
        ("cid_2", today, "creative", 91.0, 3, 510, ["Agent/MCP", "3D生成"], True),
        ("cid_3", today, "hybrid", 95.0, 4, 680, ["世界模型", "3D生成"], True),
        ("cid_4", yesterday, "algorithmic", 88.0, 2, 180, ["推理加速", "架构创新"], True),
        ("cid_5", yesterday, "creative", 86.0, 2, 260, ["Agent/MCP", "WebGPU/Shader"], True),
        ("cid_6", yesterday, "algorithmic", 84.0, 1, 90, ["深度推理", "推理加速"], True),
        ("cid_7", today, "creative", 82.0, 2, 310, ["Agent/MCP", "开源生态"], True),
        ("cid_8", yesterday, "algorithmic", 80.0, 1, 70, ["架构创新", "多模态"], True),
        ("cid_9", today, "creative", 79.0, 1, 140, ["游戏AI", "3D生成"], True),
        ("cid_10", yesterday, "hybrid", 89.5, 3, 290, ["Agent/MCP", "推理加速"], True),
        ("cid_11", today, "creative", 74.0, 1, 40, ["开源生态"], True),
        ("cid_12", today, "algorithmic", 72.0, 1, 30, ["多模态"], False),
    ]
    ids: list[str] = []
    for cid, ddate, track, score, res, delta, tags, is_sel in specs:
        seed_canonical_item(
            digest_date=ddate,
            canonical_id=cid,
            primary_title=f"Project {cid} ({track})",
            title_zh=f"项目 {cid}：前沿 {tags[0]} 突破",
            one_liner=f"这是 {cid} 的核心看点，聚焦 {tags[0]} 方向实现显著性能跃升。",
            track=track,
            sub_tags=tags,
            resonance_count=res,
            star_delta_24h=delta,
            score_final=score,
            is_selected=is_sel,
            links={
                "github": f"https://github.com/org/{cid}",
                "bad": "javascript:alert(1)",
            },
        )
        ids.append(cid)

    # Bookmark cid_8 so bookmark priority is exercised
    repo.update_user_action("cid_8", {"is_bookmarked": True, "user_note": "重点复现"})
    return ids


def test_repository_recent_items_ordering_and_fallback(
    repo: Repository,
    seed_canonical_item: Callable[..., dict[str, Any]],
) -> None:
    today = today_date_str()
    # Seed only 2 selected items and 5 unselected items -> fallback must pad to >= 6 items
    seed_canonical_item(digest_date=today, canonical_id="sel_1", score_final=85.0, is_selected=True)
    seed_canonical_item(digest_date=today, canonical_id="sel_2", score_final=80.0, is_selected=True)
    repo.update_user_action("sel_2", {"is_bookmarked": True})

    for i in range(5):
        seed_canonical_item(
            digest_date=today,
            canonical_id=f"unsel_{i}",
            score_final=70.0 + i,
            is_selected=False,
        )

    recent = repo.get_recent_selected_items(days=7, limit=40)
    cids = [it["canonical_id"] for it in recent]
    # Bookmarked sel_2 comes before sel_1, followed by unselected fallback items sorted by score_final DESC
    assert cids[0] == "sel_2"
    assert cids[1] == "sel_1"
    assert len(cids) == 7
    assert len(set(cids)) == len(cids)
    assert cids[2] == "unsel_4"


def test_weekly_generation_empty_db_and_local_fallback_idempotency(
    repo: Repository,
    seed_canonical_item: Callable[..., dict[str, Any]],
) -> None:
    tz8 = timezone(timedelta(hours=8))
    wed = datetime(2026, 12, 30, 10, 0, tzinfo=tz8)
    no_key_settings = AppSettings(gemini_api_key="", openai_api_key="", openai_base_url="")

    # 1. Empty DB must never crash
    empty_digest = asyncio.run(
        generate_weekly_digest(force=False, repo=repo, settings=no_key_settings, now=wed)
    )
    assert empty_digest["week_key"] == "2026-W53"
    assert empty_digest["week_start"] == "2026-12-28"
    assert empty_digest["week_end"] == "2027-01-03"
    assert empty_digest["top_items"] == []
    assert empty_digest["llm_model_used"] == "local-heuristic-fallback"
    assert empty_digest["stats"]["milestone_count"] == 0

    # 2. Seed rich dual-track corpus; force=False must still return cached empty digest (idempotent)
    _seed_weekly_corpus(repo, seed_canonical_item)
    cached = asyncio.run(
        generate_weekly_digest(force=False, repo=repo, settings=no_key_settings, now=wed)
    )
    assert cached["top_items"] == []
    assert cached["headline"] == empty_digest["headline"]

    # 3. force=True rebuilds with top 10 balanced dual-track milestones & hydrated canonical items
    rebuilt = asyncio.run(
        generate_weekly_digest(force=True, repo=repo, settings=no_key_settings, now=wed)
    )
    assert rebuilt["week_key"] == "2026-W53"
    assert rebuilt["llm_model_used"] == "local-heuristic-fallback"
    assert len(rebuilt["top_items"]) == 10
    assert rebuilt["stats"]["milestone_count"] == 10
    assert rebuilt["stats"]["days_covered"] >= 2
    assert rebuilt["stats"]["total_raw"] == 12
    assert rebuilt["stats"]["total_canonical"] == 12
    assert rebuilt["stats"]["total_star_delta"] > 0
    assert len(rebuilt["trends"]) >= 3

    tracks = {entry["item"]["track"] for entry in rebuilt["top_items"]}
    assert "algorithmic" in tracks
    assert "creative" in tracks
    assert "hybrid" in tracks

    # Verify hydration shape & bookmark preservation
    first_item = rebuilt["top_items"][0]["item"]
    assert first_item["canonical_id"] == "cid_8"
    assert first_item["user_action"]["is_bookmarked"] is True
    assert first_item["user_action"]["user_note"] == "重点复现"
    assert "bad" not in first_item["links"]  # javascript: sanitized away

    # Verify markdown export sanitizes URLs and includes key sections
    fname, md = repo.export_weekly_markdown("2026-W53")
    assert fname == "ai-pulse-weekly-2026-W53.md"
    assert rebuilt["headline"] in md
    assert "javascript:" not in md.lower()
    assert "https://github.com/org/cid_8" in md


# ==============================================================================
# 3. Mocked Gemini Mode: x-goog-api-key Header, 503 Failover, Redaction, Idempotency
# ==============================================================================


def test_weekly_generation_mocked_gemini_header_failover_and_idempotency(
    repo: Repository,
    seed_canonical_item: Callable[..., dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_weekly_corpus(repo, seed_canonical_item)
    tz8 = timezone(timedelta(hours=8))
    wed = datetime(2026, 12, 30, 10, 0, tzinfo=tz8)
    fake_secret = "AIzaSyFakeWeeklySecretKey9876543210"
    settings = AppSettings(
        llm_provider="gemini",
        gemini_model="gemini-3-flash-preview",
        gemini_api_key=fake_secret,
    )

    recorded_requests: list[tuple[str, dict[str, str], str]] = []

    def _mock_handler(request: httpx.Request) -> httpx.Response:
        recorded_requests.append((str(request.url), dict(request.headers), request.method))
        # Ensure API key is strictly in x-goog-api-key header and NEVER in query string
        assert "key=" not in str(request.url)
        assert fake_secret not in str(request.url)
        assert request.headers.get("x-goog-api-key") == fake_secret

        # First primary model hits 503 -> verify failover to gemini-3.5-flash-lite
        if "gemini-3-flash-preview" in str(request.url):
            return httpx.Response(503, json={"error": {"message": "Service temporarily overloaded"}})

        assert "gemini-3.5-flash-lite" in str(request.url)
        llm_json = {
            "headline": "推理加速与多模态 Agent 引爆本周开源新浪潮",
            "executive_summary": (
                "本周硬核科研聚焦稀疏注意力与推理内核，创意应用则以 Agent/MCP 与 3D 世界模型最为亮眼。"
                "多个高分项目在 GitHub 与 arXiv 形成跨平台共振，工程复现门槛进一步降低。"
            ),
            "trends": [
                {"title": "稀疏内核推动推理降本", "detail": "新一代 CUDA/Triton 内核显著压缩长上下文显存开销。", "tag": "推理加速"},
                {"title": "Agent 与 MCP 生态提速", "detail": "本地工具链与多步自动化 Agent 持续成为社区热门。", "tag": "Agent/MCP"},
                {"title": "3D 世界模型迈向实时交互", "detail": "3DGS 与物理仿真结合让实时生成可玩场景成为现实。", "tag": "3D生成"},
            ],
            "item_notes": {
                "cid_3": "双轨突破标杆：将世界模型与实时 3D 生成深度融合，跨 4 平台引发强共振。",
                "cid_8": "你已收藏的重点架构项目，在多模态推理效率上给出了清晰的工程范式。",
            },
        }
        return httpx.Response(
            200,
            json={
                "candidates": [{"content": {"parts": [{"text": json.dumps(llm_json, ensure_ascii=False)}]}}],
                "usageMetadata": {"promptTokenCount": 2400, "candidatesTokenCount": 650},
            },
        )

    def _fake_client(cfg: AppSettings, timeout: float = 45.0) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(_mock_handler), timeout=timeout)

    monkeypatch.setattr(weekly_mod, "build_async_client", _fake_client)

    digest = asyncio.run(generate_weekly_digest(force=False, repo=repo, settings=settings, now=wed))
    assert digest["llm_model_used"] == "gemini-3.5-flash-lite"
    assert digest["headline"] == "推理加速与多模态 Agent 引爆本周开源新浪潮"
    assert len(digest["trends"]) == 3
    assert digest["est_cost_cny"] > 0.0
    notes_by_cid = {e["item"]["canonical_id"]: e["weekly_note"] for e in digest["top_items"]}
    assert notes_by_cid["cid_3"].startswith("双轨突破标杆")
    assert notes_by_cid["cid_8"].startswith("你已收藏的重点架构项目")
    # Missing item_notes entries are cleanly filled by deterministic fallback
    assert all(bool(e["weekly_note"].strip()) for e in digest["top_items"])

    calls_after_first = len(recorded_requests)
    assert calls_after_first >= 2  # primary 503 (+ retries) + failover 200

    # Idempotent force=False must NOT invoke Gemini again
    digest_again = asyncio.run(generate_weekly_digest(force=False, repo=repo, settings=settings, now=wed))
    assert len(recorded_requests) == calls_after_first
    assert digest_again["headline"] == digest["headline"]

    # force=True MUST rebuild and invoke Gemini again
    digest_forced = asyncio.run(generate_weekly_digest(force=True, repo=repo, settings=settings, now=wed))
    assert len(recorded_requests) > calls_after_first
    assert digest_forced["llm_model_used"] == "gemini-3.5-flash-lite"


def test_weekly_generation_gemini_error_redacts_secret_and_falls_back(
    repo: Repository,
    seed_canonical_item: Callable[..., dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _seed_weekly_corpus(repo, seed_canonical_item)
    tz8 = timezone(timedelta(hours=8))
    wed = datetime(2026, 12, 30, 10, 0, tzinfo=tz8)
    fake_secret = "AIzaSyLeakTestSecretKey1122334455"
    settings = AppSettings(
        llm_provider="gemini",
        gemini_model="gemini-3-flash-preview",
        gemini_api_key=fake_secret,
    )

    def _error_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, text=f"Invalid request for key={fake_secret}")

    def _fake_client(cfg: AppSettings, timeout: float = 45.0) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(_error_handler), timeout=timeout)

    monkeypatch.setattr(weekly_mod, "build_async_client", _fake_client)

    with caplog.at_level(logging.WARNING, logger="ai_pulse.pipeline.weekly"):
        digest = asyncio.run(generate_weekly_digest(force=True, repo=repo, settings=settings, now=wed))

    assert digest["llm_model_used"] == "local-heuristic-fallback"
    assert len(digest["top_items"]) == 10
    assert fake_secret not in caplog.text
    assert "***REDACTED***" in caplog.text


# ==============================================================================
# 4. Monday Auto-Refresh Trigger Behavior
# ==============================================================================


def test_maybe_auto_refresh_monday_weekly_day_of_week_behavior(
    repo: Repository,
    seed_canonical_item: Callable[..., dict[str, Any]],
) -> None:
    _seed_weekly_corpus(repo, seed_canonical_item)
    tz8 = timezone(timedelta(hours=8))
    no_key_settings = AppSettings(gemini_api_key="", openai_api_key="", openai_base_url="")

    # Tuesday (2026-12-29) through Sunday (2027-01-03) must SKIP
    for day_offset in range(1, 7):
        non_monday = datetime(2026, 12, 28, 9, 0, tzinfo=tz8) + timedelta(days=day_offset)
        assert non_monday.weekday() != 0
        triggered = asyncio.run(
            maybe_auto_refresh_monday_weekly(repo=repo, settings=no_key_settings, now=non_monday)
        )
        assert triggered is False
    assert repo.list_weekly_keys() == []

    # Monday (2026-12-28) must TRIGGER once
    monday = datetime(2026, 12, 28, 7, 35, tzinfo=tz8)
    assert monday.weekday() == 0
    triggered_first = asyncio.run(
        maybe_auto_refresh_monday_weekly(repo=repo, settings=no_key_settings, now=monday)
    )
    assert triggered_first is True
    assert repo.list_weekly_keys() == ["2026-W53"]

    # Same Monday second call must be idempotent (returns False)
    triggered_second = asyncio.run(
        maybe_auto_refresh_monday_weekly(repo=repo, settings=no_key_settings, now=monday)
    )
    assert triggered_second is False


# ==============================================================================
# 5. FastAPI Routes: GET /api/weekly, POST /api/weekly/generate, Export MD, CSRF
# ==============================================================================


def test_weekly_api_contract_generate_export_and_csrf(
    client: TestClient,
    repo: Repository,
    seed_canonical_item: Callable[..., dict[str, Any]],
) -> None:
    # 1. Empty DB GET /api/weekly -> digest is null
    r_empty = client.get("/api/weekly")
    assert r_empty.status_code == 200
    body_empty = r_empty.json()
    assert body_empty["digest"] is None
    assert body_empty["available_weeks"] == []
    assert body_empty["refresh_schedule"] == "每周一自动刷新"
    assert "（周一）" in body_empty["next_monday_refresh"]
    assert isinstance(body_empty["is_monday_today"], bool)

    # 2. Seed items and POST /api/weekly/generate
    _seed_weekly_corpus(repo, seed_canonical_item)
    r_gen = client.post("/api/weekly/generate", json={"force": True})
    assert r_gen.status_code == 200
    gen_body = r_gen.json()
    assert gen_body["ok"] is True
    assert gen_body["digest"] is not None
    wk = gen_body["digest"]["week_key"]
    assert wk in gen_body["available_weeks"]
    assert "（周一）" in gen_body["next_monday_refresh"]

    digest = gen_body["digest"]
    for key in (
        "week_key",
        "week_start",
        "week_end",
        "headline",
        "executive_summary",
        "trends",
        "top_items",
        "stats",
        "llm_model_used",
        "est_cost_cny",
        "generated_at",
    ):
        assert key in digest

    assert len(digest["top_items"]) == 10
    top0 = digest["top_items"][0]
    assert set(top0.keys()) == {"rank", "weekly_note", "item"}
    assert top0["rank"] == 1
    # Verify exact canonical item shape matching /api/digest
    for item_key in (
        "canonical_id",
        "digest_date",
        "primary_title",
        "title_zh",
        "one_liner",
        "why_it_matters",
        "track",
        "sub_tags",
        "links",
        "source_types",
        "resonance_count",
        "stars",
        "star_delta_24h",
        "scores",
        "user_action",
    ):
        assert item_key in top0["item"]

    # 3. GET /api/weekly?week=latest and explicit week key
    r_latest = client.get("/api/weekly", params={"week": "latest"})
    assert r_latest.status_code == 200
    assert r_latest.json()["digest"]["week_key"] == wk
    assert r_latest.json()["available_weeks"] == [wk]

    r_specific = client.get("/api/weekly", params={"week": wk})
    assert r_specific.status_code == 200
    assert r_specific.json()["digest"]["week_key"] == wk

    # 4. GET /api/weekly/export.md?week=latest
    r_md = client.get("/api/weekly/export.md", params={"week": "latest"})
    assert r_md.status_code == 200
    assert "text/markdown" in r_md.headers["content-type"]
    assert "charset=utf-8" in r_md.headers["content-type"].lower()
    assert f'filename="ai-pulse-weekly-{wk}.md"' in r_md.headers["content-disposition"]
    md_text = r_md.content.decode("utf-8")
    assert digest["headline"] in md_text
    assert "## 本周核心趋势" in md_text
    assert "javascript:" not in md_text.lower()

    # 5. CSRF 403 enforcement on cross-origin POST /api/weekly/generate
    r_csrf_origin = client.post(
        "/api/weekly/generate",
        json={"force": True},
        headers={"Origin": "https://evil.example"},
    )
    assert r_csrf_origin.status_code == 403

    r_csrf_fetch = client.post(
        "/api/weekly/generate",
        json={"force": True},
        headers={"Sec-Fetch-Site": "cross-site"},
    )
    assert r_csrf_fetch.status_code == 403

    r_csrf_referer = client.post(
        "/api/weekly/generate",
        json={"force": True},
        headers={"Referer": "https://attacker.example/csrf.html"},
    )
    assert r_csrf_referer.status_code == 403
