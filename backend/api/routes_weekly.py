"""Weekly AI Digest (每周 AI 简报) FastAPI routes."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Body, Query
from fastapi.responses import Response

from backend.api.schemas import WeeklyGenerateRequest
from backend.config import load_settings
from backend.pipeline.weekly import generate_weekly_digest, next_monday_refresh_str
from backend.storage.repository import Repository

router = APIRouter(prefix="/api", tags=["weekly"])


@router.get("/weekly")
async def get_weekly(week: str = Query(default="latest")) -> dict[str, Any]:
    repo = Repository()
    settings = load_settings()
    now_local = datetime.now().astimezone()
    digest = repo.get_weekly_digest(week_key=week)
    available_weeks = repo.list_weekly_keys()
    return {
        "digest": digest,
        "available_weeks": available_weeks,
        "refresh_schedule": "每周一自动刷新",
        "next_monday_refresh": next_monday_refresh_str(settings.schedule_time, now=now_local),
        "is_monday_today": now_local.weekday() == 0,
    }


@router.post("/weekly/generate")
async def post_weekly_generate(
    body: WeeklyGenerateRequest | None = Body(default=None),
) -> dict[str, Any]:
    force = body.force if body is not None else True
    days = body.days if body is not None else 7
    repo = Repository()
    settings = load_settings()
    digest = await generate_weekly_digest(force=force, days=days, repo=repo, settings=settings)
    return {
        "ok": True,
        "digest": digest,
        "available_weeks": repo.list_weekly_keys(),
        "next_monday_refresh": next_monday_refresh_str(settings.schedule_time),
    }


@router.get("/weekly/export.md")
async def export_weekly_md(week: str = Query(default="latest")) -> Response:
    repo = Repository()
    filename, md = repo.export_weekly_markdown(week_key=week)
    return Response(
        content=md.encode("utf-8"),
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
