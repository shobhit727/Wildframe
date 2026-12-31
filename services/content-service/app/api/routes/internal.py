"""Service-to-service routes. Callers present ``X-Internal-Token``; the gateway
does not forward these paths."""

import hmac
from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Security
from fastapi.security import APIKeyHeader
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import db_manager
from app.core.settings import settings
from app.services.media import PENDING, UploadRefused, check_upload_target, record_version

internal_token = APIKeyHeader(name="X-Internal-Token", auto_error=False)


def require_internal_token(
    x_internal_token: Annotated[str | None, Security(internal_token)],
) -> None:
    """Check the X-Internal-Token header with a constant-time compare. 503 when no token is
    configured, so the internal API stays closed."""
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


# Body of the internal call that records an uploaded title file: who uploaded it, the upload and job
# ids,
# its SHA-256 checksum and the upload time.
class MediaState(BaseModel):
    creator_id: UUID
    episode_id: UUID | None = None
    upload_id: UUID
    job_id: UUID
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    uploaded_at: datetime


async def _check(session, content_id, episode_id, creator_id) -> None:
    try:
        await check_upload_target(session, content_id, episode_id, creator_id)
    except UploadRefused as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


# Internal check before a creator uploads: 409 if the title or episode is not open to that creator,
# else allowed.
@router.get("/titles/{content_id}/upload-target")
async def upload_target(
    content_id: UUID,
    creator_id: UUID,
    session: Session,
    episode_id: UUID | None = None,
) -> dict[str, bool]:
    await _check(session, content_id, episode_id, creator_id)
    return {"allowed": True}


# Internal call that records a new media version for a title. The version is stored as pending; 409
# if refused.
@router.put("/titles/{content_id}/media")
async def put_media(content_id: UUID, body: MediaState, session: Session) -> dict[str, str]:
    await _check(session, content_id, body.episode_id, body.creator_id)
    try:
        await record_version(
            session,
            content_id=content_id,
            episode_id=body.episode_id,
            upload_id=body.upload_id,
            job_id=body.job_id,
            sha256=body.sha256,
            uploaded_at=body.uploaded_at,
        )
    except UploadRefused as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"status": PENDING}
