"""Daily Digest API routes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query

from backend.storage.repository import Repository

router = APIRouter(prefix="/api", tags=["digest"])


@router.get("/digest")
async def get_digest(
    date: str = Query(default="latest"),
    track: str = Query(default="all"),
    source: str = Query(default="all"),
    sort: str = Query(default="score"),
    q: str = Query(default=""),
) -> dict[str, Any]:
    repo = Repository()
    return repo.get_digest(date=date, track=track, source=source, sort=sort, q=q)
