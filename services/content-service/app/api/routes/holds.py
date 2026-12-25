"""Takedown holds, set by moderation-service. Callers present
``X-Internal-Token``; the gateway has no route to these paths."""

import hmac
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Security
from fastapi.security import APIKeyHeader
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import db_manager
from app.core.settings import settings
from app.services import ContentService, HoldConflict

internal_token = APIKeyHeader(name="X-Internal-Token", auto_error=False)


def require_internal_token(
    x_internal_token: Annotated[str | None, Security(internal_token)],
) -> None:
    expected = settings.INTERNAL_API_TOKEN
    if not expected:
        raise HTTPException(status_code=503, detail="Internal API is not configured")
    if not hmac.compare_digest((x_internal_token or "").encode(), expected.encode()):
        raise HTTPException(status_code=401, detail="Unauthorized")


router = APIRouter(
    prefix="/api/v1/internal/titles",
    tags=["internal"],
    dependencies=[Depends(require_internal_token)],
)


def get_hold_service(
    session: Annotated[AsyncSession, Depends(db_manager.get_session)],
) -> ContentService:
    return ContentService(session)


@router.put("/{content_id}/holds/{hold_id}")
async def place_hold(
    content_id: UUID,
    hold_id: UUID,
    service: Annotated[ContentService, Depends(get_hold_service)],
) -> dict:
    try:
        placed = await service.place_hold(content_id, hold_id)
    except HoldConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if not placed:
        raise HTTPException(status_code=404, detail="Content not found")
    return {"held": True}


@router.delete("/{content_id}/holds/{hold_id}")
async def release_hold(
    content_id: UUID,
    hold_id: UUID,
    service: Annotated[ContentService, Depends(get_hold_service)],
) -> dict:
    if not await service.release_hold(content_id, hold_id):
        raise HTTPException(status_code=404, detail="No such hold")
    return {"held": False}
