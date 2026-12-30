# AI Pulse — Shared FastAPI ↔ Frontend API Contract (v1.0)

Base URL: `http://127.0.0.1:8765` (same-origin static hosting from `backend/static/`).

## 1. Daily Digest & Items

### `GET /api/digest`
Query params: `date=latest` (`YYYY-MM-DD` or `latest`), `track=all` (`all|creative|algorithmic|hybrid|breakout`), `source=all` (`all|x|github|arxiv|hf_paper|hf_space|hn|rss`), `sort=score` (`score|velocity|recent|resonance`), `q=` (optional search).

Response `200 OK`:
```json
{
  "digest_date": "2026-12-29",
  "available_dates": ["2026-12-29"],
  "issue_number": 1,
  "summary_stats": {
    "total_raw": 420,
    "total_canonical": 185,
    "selected_count": 16,
    "resonance_3plus": 3,
    "total_star_delta_24h": 6420,
    "slop_filtered": 28,
    "est_cost_cny": 0.08,
    "llm_mode": "gemini-2.5-flash",
    "gemini_key_configured": true,
    "last_sync_at": "2026-12-29T17:10:00+08:00"
  },
  "items": [
    {
      "canonical_id": "gh_example",
      "digest_date": "2026-12-29",
      "primary_title": "Original English Title",
      "title_zh": "中文精炼标题",
      "subtitle": "owner/repo · arXiv:2612.12345",
      "one_liner": "一句话看点",
      "why_it_matters": ["要点1", "要点2", "要点3"],
      "mechanism_note": "核心机制或玩法拆解",
      "track": "hybrid",
      "sub_tags": ["3D生成", "WebGPU"],
      "repro_difficulty": 2,
      "repro_note": "提供在线 Demo / 单卡 12GB 可运行",
      "read_time_min": 3,
      "links": {
        "github": "https://github.com/...",
        "arxiv": "https://arxiv.org/abs/...",
        "demo": "https://huggingface.co/spaces/...",
        "x": "https://x.com/...",
        "hn": "https://news.ycombinator.com/item?id=...",
        "web": "https://..."
      },
      "source_types": ["github", "hf_paper", "arxiv"],
      "resonance_count": 3,
      "resonance_timeline": [
        {"time": "08:15", "source": "github", "label": "GitHub", "detail": "开源仓库 24h 暴涨 +420 ★"}
      ],
      "stars": 1420,
      "star_delta_24h": 420,
      "sparkline": [24, 58, 120, 260, 510, 1000, 1420],
      "media_thumb_url": "/media/thumbs/gh_example.jpg",
      "art_seed": "3dgs",
      "scores": {
        "final": 92.4,
        "velocity": 88,
        "pedigree": 80,
        "resonance": 85,
        "novelty": 94,
        "llm_algo": 82,
        "llm_creative": 94,
        "slop_penalty": 0
      },
      "llm_model_used": "gemini-2.5-flash",
      "can_split": true,
      "user_action": {
        "is_read": false,
        "is_bookmarked": false,
        "repro_status": "none",
        "feedback": 0,
        "user_note": ""
      }
    }
  ]
}
```
Allowed `art_seed` values for fallback procedural SVG artwork: `"3dgs" | "game" | "blender" | "shader" | "voxel" | "sparse" | "world" | "mcts" | "kernel" | "agent" | "render" | "graph"`.

## 2. Live Sync Pipeline

### `POST /api/sync`
Body: `{ "force": true }`
Response: `{ "started": true, "run_id": "run_...", "already_running": false }`

### `GET /api/sync/status`
Response:
```json
{
  "running": false,
  "run_id": "run_...",
  "stage": "done",
  "stage_label": "同步完成",
  "progress": 100,
  "stages": [
    {"key": "github", "name": "GitHub 飙升与 Trending", "status": "ok", "count": 48, "duration_ms": 1820, "error": null},
    {"key": "hf_arxiv", "name": "arXiv + HF Daily Papers & Spaces", "status": "ok", "count": 62, "duration_ms": 2100, "error": null},
    {"key": "community", "name": "Hacker News + 顶级 Lab RSS", "status": "ok", "count": 35, "duration_ms": 1400, "error": null},
    {"key": "x", "name": "X / Bluesky 信号流", "status": "ok", "count": 24, "duration_ms": 1200, "error": null},
    {"key": "fuse_score", "name": "跨源归并与 Gemini 2.5 Flash 精评", "status": "ok", "count": 16, "duration_ms": 9400, "error": null}
  ],
  "last_completed_at": "2026-12-29T17:10:00+08:00",
  "error": null
}
```

## 3. User Actions, Split Mis-Merge & Vault

### `POST /api/items/{canonical_id}/action`
Body (all fields optional): `{ "is_read": true, "is_bookmarked": true, "repro_status": "want_to_try", "feedback": 1, "user_note": "..." }`
Response: `{ "ok": true, "canonical_id": "...", "user_action": { ... } }`

### `POST /api/items/{canonical_id}/split`
Response: `{ "ok": true, "canonical_id": "...", "split_count": 2, "new_ids": ["...", "..."] }`

### `GET /api/vault`
Query param: `q=` (optional FTS5 search query).
Response: `{ "total": 3, "items": [ ...same Item shape... ] }`

### `GET /api/vault/export.md`
Returns `text/markdown; charset=utf-8` attachment (`ai-pulse-vault-YYYY-MM-DD.md`).

## 4. System Health & Settings

### `GET /api/system/status`
Response:
```json
{
  "app_version": "0.1.0",
  "db_path": "data/ai_pulse.db",
  "total_raw_items": 420,
  "total_canonical_items": 185,
  "bookmarked_count": 2,
  "today_tokens": {"prompt": 48200, "completion": 17400, "est_cost_cny": 0.09},
  "llm_provider": "gemini",
  "gemini_model": "gemini-2.5-flash",
  "has_gemini_key": true,
  "x_tier": 0,
  "proxy_url": "",
  "sources": [
    {"key": "github", "name": "GitHub Breakout & Trending", "status": "ok", "items_count": 48, "duration_ms": 1820, "last_run_at": "...", "error": null}
  ]
}
```

### `GET /api/system/settings`
Response:
```json
{
  "llm_provider": "gemini",
  "gemini_model": "gemini-2.5-flash",
  "gemini_api_key_masked": "AIza...8x2Q",
  "has_gemini_key": true,
  "openai_base_url": "",
  "openai_model": "",
  "has_openai_key": false,
  "has_github_token": false,
  "x_tier": 0,
  "has_x_api_key": false,
  "track_a_ratio": 50,
  "daily_limit": 16,
  "proxy_url": "",
  "schedule_time": "07:30"
}
```

### `POST /api/system/settings`
Body (all optional; secret fields only updated if provided and not containing `...`):
`{ "llm_provider", "gemini_model", "gemini_api_key", "openai_base_url", "openai_model", "openai_api_key", "github_token", "x_tier", "x_api_key", "track_a_ratio", "daily_limit", "proxy_url", "schedule_time" }`
Response: `{ "ok": true, "settings": { ...same GET shape... } }`

## 5. Static Media
- `GET /media/thumbs/{filename}` serves cached preview thumbnails from `data/thumbs/`.
