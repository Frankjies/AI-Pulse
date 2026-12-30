"""FastAPI Contract, Validation, Vault/Export, SQLite WAL Concurrency, and Frontend Static Audit Tests."""

from __future__ import annotations

import concurrent.futures
import json
import re
import subprocess
from pathlib import Path
from typing import Any, Callable

import pytest
from fastapi.testclient import TestClient

from backend.storage.db import Database
from backend.storage.repository import Repository

REPO_ROOT = Path(__file__).resolve().parent.parent
INDEX_HTML_PATH = REPO_ROOT / "backend" / "static" / "index.html"


# ==============================================================================
# 1. FastAPI Contract: Empty DB, Date / Track / Source / Sort Filtering
# ==============================================================================


def test_empty_db_digest_and_system_status_contract(client: TestClient) -> None:
    """Empty DB GET /api/digest and /api/system/status must return valid contract shapes with zero items."""
    r_digest = client.get("/api/digest")
    assert r_digest.status_code == 200
    d = r_digest.json()
    assert set(("digest_date", "available_dates", "issue_number", "summary_stats", "items")).issubset(d.keys())
    assert d["items"] == []
    assert d["summary_stats"]["selected_count"] == 0
    assert d["summary_stats"]["total_raw"] == 0
    assert d["summary_stats"]["gemini_key_configured"] is False

    r_status = client.get("/api/system/status")
    assert r_status.status_code == 200
    st = r_status.json()
    assert st["total_raw_items"] == 0
    assert st["total_canonical_items"] == 0
    assert st["bookmarked_count"] == 0
    assert len(st["sources"]) == 5


def test_digest_date_track_source_and_sort_filtering(
    client: TestClient,
    seed_canonical_item: Callable[..., dict[str, Any]],
) -> None:
    """Verify date, track (all/creative/algorithmic/hybrid/breakout), source, and sort filters on /api/digest."""
    # Day 1 (older)
    seed_canonical_item(
        digest_date="2026-12-28",
        canonical_id="day1_item",
        primary_title="Old Day Paper",
        track="algorithmic",
        source_types=["arxiv"],
        resonance_count=1,
        star_delta_24h=0,
        score_velocity=40.0,
        score_final=75.0,
    )

    # Day 2 (latest): 3 items spanning algorithmic, creative, hybrid
    seed_canonical_item(
        digest_date="2026-12-29",
        canonical_id="day2_algo",
        primary_title="Algorithmic Transformer Kernel",
        track="algorithmic",
        source_types=["arxiv"],
        resonance_count=1,
        stars=100,
        star_delta_24h=10,
        score_velocity=45.0,
        score_final=92.0,
    )
    seed_canonical_item(
        digest_date="2026-12-29",
        canonical_id="day2_creative",
        primary_title="Creative WebGPU Game Engine",
        track="creative",
        source_types=["github"],
        resonance_count=1,
        stars=800,
        star_delta_24h=420,
        score_velocity=95.0,
        score_final=82.0,
    )
    seed_canonical_item(
        digest_date="2026-12-29",
        canonical_id="day2_hybrid",
        primary_title="Hybrid 3DGS Physics World Model",
        track="hybrid",
        source_types=["github", "arxiv", "hf_space"],
        resonance_count=3,
        stars=500,
        star_delta_24h=90,
        score_velocity=78.0,
        score_final=88.0,
    )

    # Latest date resolves to 2026-12-29 (issue #2)
    r_latest = client.get("/api/digest")
    assert r_latest.status_code == 200
    body_latest = r_latest.json()
    assert body_latest["digest_date"] == "2026-12-29"
    assert body_latest["available_dates"] == ["2026-12-29", "2026-12-28"]
    assert body_latest["issue_number"] == 2
    assert [it["canonical_id"] for it in body_latest["items"]] == ["day2_algo", "day2_hybrid", "day2_creative"]

    # Explicit older date filter
    r_day1 = client.get("/api/digest", params={"date": "2026-12-28"})
    assert r_day1.status_code == 200
    assert r_day1.json()["issue_number"] == 1
    assert [it["canonical_id"] for it in r_day1.json()["items"]] == ["day1_item"]

    # Track filters (creative includes hybrid; algorithmic includes hybrid; hybrid is exact; breakout filters velocity/delta)
    r_cr = client.get("/api/digest", params={"date": "2026-12-29", "track": "creative"})
    assert {it["canonical_id"] for it in r_cr.json()["items"]} == {"day2_creative", "day2_hybrid"}

    r_al = client.get("/api/digest", params={"date": "2026-12-29", "track": "algorithmic"})
    assert {it["canonical_id"] for it in r_al.json()["items"]} == {"day2_algo", "day2_hybrid"}

    r_hy = client.get("/api/digest", params={"date": "2026-12-29", "track": "hybrid"})
    assert [it["canonical_id"] for it in r_hy.json()["items"]] == ["day2_hybrid"]

    r_br = client.get("/api/digest", params={"date": "2026-12-29", "track": "breakout"})
    assert {it["canonical_id"] for it in r_br.json()["items"]} == {"day2_creative", "day2_hybrid"}

    # Source filter
    r_sp = client.get("/api/digest", params={"date": "2026-12-29", "source": "hf_space"})
    assert [it["canonical_id"] for it in r_sp.json()["items"]] == ["day2_hybrid"]

    # Sort filters
    r_vel = client.get("/api/digest", params={"date": "2026-12-29", "sort": "velocity"})
    assert [it["canonical_id"] for it in r_vel.json()["items"]] == ["day2_creative", "day2_hybrid", "day2_algo"]

    r_res = client.get("/api/digest", params={"date": "2026-12-29", "sort": "resonance"})
    assert r_res.json()["items"][0]["canonical_id"] == "day2_hybrid"


# ==============================================================================
# 2. 404 & 422 Validation Contracts
# ==============================================================================


def test_404_on_nonexistent_item_action_and_split(client: TestClient) -> None:
    """Action and split endpoints must return HTTP 404 for unknown canonical_id."""
    r_act = client.post("/api/items/nonexistent_cid_999/action", json={"is_read": True})
    assert r_act.status_code == 404

    r_split = client.post("/api/items/nonexistent_cid_999/split")
    assert r_split.status_code == 404


@pytest.mark.parametrize("bad_feedback", [-2, 2, 99])
def test_422_on_out_of_range_feedback(
    client: TestClient,
    seed_canonical_item: Callable[..., dict[str, Any]],
    bad_feedback: int,
) -> None:
    """POST /api/items/{id}/action must reject feedback outside [-1, 1] with HTTP 422."""
    seed_canonical_item(canonical_id="val_item_1")
    resp = client.post("/api/items/val_item_1/action", json={"feedback": bad_feedback})
    assert resp.status_code == 422


@pytest.mark.parametrize(
    "bad_settings",
    [
        {"track_a_ratio": -1},
        {"track_a_ratio": 101},
        {"daily_limit": 3},
        {"daily_limit": 41},
        {"llm_candidate_pool": 29},
        {"llm_candidate_pool": 201},
        {"x_tier": -1},
        {"x_tier": 3},
    ],
)
def test_422_on_out_of_range_settings(client: TestClient, bad_settings: dict[str, Any]) -> None:
    """POST /api/system/settings must reject out-of-range numeric parameters with HTTP 422."""
    resp = client.post("/api/system/settings", json=bad_settings)
    assert resp.status_code == 422


# ==============================================================================
# 3. Vault Bookmark, Note, FTS5 Search & Markdown Export
# ==============================================================================


def test_vault_bookmark_note_fts5_search_and_markdown_export(
    client: TestClient,
    seed_canonical_item: Callable[..., dict[str, Any]],
) -> None:
    """Verify full Vault workflow: bookmark + Chinese note -> FTS5 search -> UTF-8 Markdown export."""
    seed_canonical_item(
        canonical_id="vault_item_1",
        primary_title="GaussianWorld: Interactive 3DGS Sandbox",
        title_zh="GaussianWorld：实时 3DGS 物理世界沙盒",
        sub_tags=["3D生成", "WebGPU"],
    )
    seed_canonical_item(
        canonical_id="vault_item_2",
        primary_title="Unbookmarked Item",
        title_zh="未收藏条目",
    )

    # Bookmark item 1 with repro_status and note
    r_act = client.post(
        "/api/items/vault_item_1/action",
        json={
            "is_bookmarked": True,
            "is_read": True,
            "repro_status": "want_to_try",
            "feedback": 1,
            "user_note": "本周用 RTX4090 复现这个 3DGS 着色器管线",
        },
    )
    assert r_act.status_code == 200
    assert r_act.json()["user_action"]["is_bookmarked"] is True

    # Vault lists ONLY bookmarked items
    r_all = client.get("/api/vault")
    assert r_all.status_code == 200
    assert r_all.json()["total"] == 1
    assert r_all.json()["items"][0]["canonical_id"] == "vault_item_1"

    # FTS5 search matches note keyword and title keyword
    r_q_note = client.get("/api/vault", params={"q": "RTX4090"})
    assert r_q_note.status_code == 200
    assert r_q_note.json()["total"] == 1

    r_q_miss = client.get("/api/vault", params={"q": "CompletelyNonexistentTokenXYZ"})
    assert r_q_miss.status_code == 200
    assert r_q_miss.json()["total"] == 0

    # Markdown export headers + UTF-8 content
    r_md = client.get("/api/vault/export.md")
    assert r_md.status_code == 200
    assert "text/markdown" in r_md.headers["content-type"].lower()
    assert "utf-8" in r_md.headers["content-type"].lower()
    cd = r_md.headers.get("content-disposition", "")
    assert "attachment" in cd and "ai-pulse-vault-" in cd and cd.endswith('.md"')

    md_text = r_md.content.decode("utf-8")
    assert "# AI Pulse 灵感收藏库" in md_text
    assert "GaussianWorld：实时 3DGS 物理世界沙盒" in md_text
    assert "RTX4090" in md_text
    assert "want_to_try" in md_text


# ==============================================================================
# 4. SQLite Concurrent Read/Write Threads under WAL
# ==============================================================================


def test_sqlite_concurrent_read_write_threads_under_wal(db: Database, repo: Repository) -> None:
    """Concurrent multi-threaded readers and writers under WAL must succeed with zero lock errors."""
    with db.read_conn() as conn:
        mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
    assert str(mode).lower() == "wal"

    errors: list[Exception] = []

    def _writer(worker_id: int) -> None:
        try:
            for j in range(15):
                cid = f"wal_w{worker_id}_i{j}"
                repo.save_canonical_items(
                    "2026-12-29",
                    [
                        {
                            "canonical_id": cid,
                            "primary_title": f"Concurrent Item {worker_id}-{j}",
                            "title_zh": f"并发测试项目 {worker_id}-{j}",
                            "track": "creative",
                            "links": {"web": f"https://example.com/{cid}"},
                            "source_types": ["github"],
                            "score_final": 70.0 + j,
                            "is_selected": True,
                        }
                    ],
                    reset_selection_for_date=False,
                )
                repo.update_user_action(
                    cid,
                    {"is_bookmarked": (j % 2 == 0), "user_note": f"note-{worker_id}-{j}"},
                )
        except Exception as exc:
            errors.append(exc)

    def _reader(_worker_id: int) -> None:
        try:
            for _ in range(25):
                repo.get_digest(date="2026-12-29")
                repo.get_vault_items(q="Concurrent")
                repo.get_system_status()
        except Exception as exc:
            errors.append(exc)

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        futs = [pool.submit(_writer, w) for w in range(4)] + [pool.submit(_reader, r) for r in range(4)]
        for f in concurrent.futures.as_completed(futs):
            f.result()

    assert errors == [], f"SQLite WAL concurrency errors encountered: {errors}"
    digest = repo.get_digest(date="2026-12-29")
    assert digest["summary_stats"]["selected_count"] == 60
    vault = repo.get_vault_items()
    assert vault["total"] == 32  # 4 workers * 8 even indices (0,2,4,6,8,10,12,14)


# ==============================================================================
# 5. Frontend Static Audit Tests (JS Syntax, DOM IDs, javascript: URL Guard)
# ==============================================================================


def test_frontend_index_html_js_syntax_valid(tmp_path: Path) -> None:
    """Extract inline <script> blocks from backend/static/index.html and validate syntax with `node --check`."""
    html_text = INDEX_HTML_PATH.read_text(encoding="utf-8")
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>([\s\S]*?)</script>", html_text, flags=re.IGNORECASE)
    assert len(scripts) >= 1, "Expected at least one inline <script> block in backend/static/index.html"

    for idx, js_code in enumerate(scripts):
        js_file = tmp_path / f"inline_script_{idx}.js"
        js_file.write_text(js_code, encoding="utf-8")
        proc = subprocess.run(["node", "--check", str(js_file)], capture_output=True, text=True, timeout=15)
        assert proc.returncode == 0, f"JS syntax error in index.html <script> #{idx}:\n{proc.stderr}"


def test_frontend_index_html_zero_missing_dom_ids() -> None:
    """Every document.getElementById('...') in index.html must match an id='...' defined in HTML/templates."""
    html_text = INDEX_HTML_PATH.read_text(encoding="utf-8")
    defined_ids = set(re.findall(r"""\bid=["']([^"'${}]+)["']""", html_text))
    referenced_ids = set(re.findall(r"""document\.getElementById\(\s*["']([^"']+)["']\s*\)""", html_text))

    assert len(referenced_ids) > 20, "Sanity check: expected >20 getElementById references in SPA"
    missing = sorted(referenced_ids - defined_ids)
    assert missing == [], f"Missing DOM IDs referenced via getElementById() in index.html: {missing}"


def test_frontend_blocks_javascript_urls_before_rendering_href() -> None:
    """Audit index.html openDrawer() and deckOpenPrimaryLink() to verify javascript: URLs are blocked before href."""
    html_text = INDEX_HTML_PATH.read_text(encoding="utf-8")

    # Locate normalizeItem + openDrawer + deckOpenPrimaryLink
    m_norm = re.search(r"function normalizeItem\s*\(raw\)\s*\{[\s\S]*?\n\s{6}\}", html_text)
    m_drawer = re.search(r"function openDrawer\s*\(id\)\s*\{[\s\S]*?\n\s{6}\}", html_text)
    m_deck = re.search(r"function deckOpenPrimaryLink\s*\(item\)\s*\{[\s\S]*?\n\s{6}\}", html_text)
    assert m_norm and m_drawer and m_deck

    # Check if ANY safe URL protocol filter exists across link normalization or link rendering
    combined = "\n".join([m_norm.group(0), m_drawer.group(0), m_deck.group(0)])
    has_protocol_guard = bool(
        re.search(r"https?:\/\/|protocol\s*===|startsWith\(['\"]https?:", combined, flags=re.IGNORECASE)
    )
    assert has_protocol_guard, (
        "SECURITY BUG in backend/static/index.html: item.links URLs are inserted directly into "
        '<a class="link-pill" href="${escHtml(url)}"> and window.open(url) without blocking javascript:/data: protocols!'
    )
