"""Service-to-service routes. Callers present ``X-Internal-Token``; the gateway
does not forward these paths."""

import hmac
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Security
from fastapi.security import APIKeyHeader
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import db_manager
from app.core.settings import settings
from app.services.media import UploadRefused, access_terms, check_upload_target, record_media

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
    prefix="/api/v1/internal",
    tags=["internal"],
    dependencies=[Depends(require_internal_token)],
)

Session = Annotated[AsyncSession, Depends(db_manager.get_session)]


class MediaState(BaseModel):
    creator_id: UUID
    episode_id: UUID | None = None
    job_id: UUID
    status: Literal["ready", "failed"]


async def _check(session, content_id, episode_id, creator_id) -> None:
    try:
        await check_upload_target(session, content_id, episode_id, creator_id)
    except UploadRefused as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/titles/{content_id}/upload-target")
async def upload_target(
    content_id: UUID,
    creator_id: UUID,
    session: Session,
    episode_id: UUID | None = None,
) -> dict[str, bool]:
    await _check(session, content_id, episode_id, creator_id)
    return {"allowed": True}


@router.put("/titles/{content_id}/media")
async def put_media(content_id: UUID, body: MediaState, session: Session) -> dict[str, str]:
    await _check(session, content_id, body.episode_id, body.creator_id)
    await record_media(
        session,
        content_id=content_id,
        episode_id=body.episode_id,
        job_id=body.job_id,
        status=body.status,
    )
    return {"status": body.status}


@router.get("/access-terms")
async def get_access_terms(
    session: Session,
    content_id: UUID | None = None,
    episode_id: UUID | None = None,
) -> dict[str, str | bool | float | None]:
    """On what terms a published title (or one of its episodes) may be watched."""
    if content_id is None and episode_id is None:
        raise HTTPException(status_code=422, detail="content_id or episode_id is required")
    terms = await access_terms(session, content_id, episode_id)
    if terms is None:
        raise HTTPException(status_code=404, detail="Content not available")
    return terms
