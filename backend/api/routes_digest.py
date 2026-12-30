"""Daily Digest, On-Demand Deep Dive, and Instant Retranslate API routes."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Body, HTTPException, Query
from pydantic import BaseModel

from backend.config import load_settings
from backend.pipeline.deep_dive import generate_item_deep_dive
from backend.pipeline.retranslate import retranslate_edition_items
from backend.storage.repository import Repository, today_date_str

router = APIRouter(prefix="/api", tags=["digest"])


class DeepDiveRequest(BaseModel):
    lang: Literal["zh", "en"] | None = None
    force: bool = False


class RetranslateRequest(BaseModel):
    date: str | None = None
    target_lang: Literal["zh", "en"] | None = None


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


@router.post("/digest/retranslate")
async def post_digest_retranslate(
    body: RetranslateRequest | None = Body(default=None),
) -> dict[str, Any]:
    repo = Repository()
    settings = load_settings()

    target_lang = (
        body.target_lang
        if body is not None and body.target_lang is not None
        else settings.output_language
    ) or "zh"

    req_date = (body.date or "").strip() if body is not None else ""
    if req_date and req_date != "latest":
        digest_date = req_date
    else:
        available = repo.get_available_dates()
        digest_date = available[0] if available else today_date_str()

    return await retranslate_edition_items(
        repo=repo,
        digest_date=digest_date,
        target_lang=target_lang,
        settings=settings,
    )


@router.get("/items/{canonical_id}/deep-dive")
async def get_item_deep_dive(
    canonical_id: str,
    lang: Literal["zh", "en"] | None = Query(default=None),
) -> dict[str, Any]:
    repo = Repository()
    settings = load_settings()
    target_lang = lang or settings.output_language or "zh"

    detail = repo.get_item_detail(canonical_id)
    if detail is None:
        raise HTTPException(status_code=404, detail=f"Item not found: {canonical_id}")

    cached = repo.get_item_deep_dive(canonical_id, target_lang)
    if cached is not None:
        return cached

    return {
        "canonical_id": canonical_id,
        "lang": target_lang,
        "cached": False,
        "model_used": "",
        "est_cost_cny": 0.0,
        "generated_at": None,
        "content": None,
    }


@router.post("/items/{canonical_id}/deep-dive")
async def post_item_deep_dive(
    canonical_id: str,
    body: DeepDiveRequest | None = Body(default=None),
) -> dict[str, Any]:
    repo = Repository()
    settings = load_settings()
    req_lang = body.lang if body is not None else None
    force = bool(body.force) if body is not None else False
    try:
        return await generate_item_deep_dive(
            repo=repo,
            canonical_id=canonical_id,
            settings=settings,
            lang=req_lang,
            force=force,
        )
    except KeyError:
        raise HTTPException(status_code=404, detail=f"Item not found: {canonical_id}")
