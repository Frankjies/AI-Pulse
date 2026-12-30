"""User Actions, Split Mis-Merge, and Vault API routes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response

from backend.api.schemas import UserActionUpdate
from backend.storage.repository import Repository, today_date_str

router = APIRouter(prefix="/api", tags=["vault"])


@router.post("/items/{canonical_id}/action")
async def update_item_action(canonical_id: str, body: UserActionUpdate) -> dict[str, Any]:
    repo = Repository()
    updated = repo.update_user_action(canonical_id, body.model_dump(exclude_none=True))
    if updated is None:
        raise HTTPException(status_code=404, detail=f"Item not found: {canonical_id}")
    return {
        "ok": True,
        "canonical_id": canonical_id,
        "user_action": updated,
    }


@router.post("/items/{canonical_id}/split")
async def split_item(canonical_id: str) -> dict[str, Any]:
    repo = Repository()
    result = repo.split_canonical_item(canonical_id)
    if result is None:
        raise HTTPException(status_code=404, detail=f"Item not found: {canonical_id}")
    return result


@router.get("/vault")
async def get_vault(q: str = Query(default="")) -> dict[str, Any]:
    repo = Repository()
    return repo.get_vault_items(q=q)


@router.get("/vault/export.md")
async def export_vault_md() -> Response:
    repo = Repository()
    md = repo.export_vault_markdown()
    filename = f"ai-pulse-vault-{today_date_str()}.md"
    return Response(
        content=md.encode("utf-8"),
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
