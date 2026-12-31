"""Service-to-service routes. Callers present ``X-Internal-Token``; the gateway
does not forward these paths."""

import hmac
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Security
from fastapi.security import APIKeyHeader
from pydantic import BaseModel, model_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import db_manager
from app.core.settings import settings
from app.repositories import MediaAssetRepository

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


# Body of the internal call that registers a finished transcoding job's HLS playlist as a media
# asset.
# The master playlist path must belong to that job.
class MediaAssetRegistration(BaseModel):
    content_id: UUID
    episode_id: UUID | None = None
    job_id: UUID
    hls_master_key: str

    @model_validator(mode="after")
    def key_belongs_to_the_job(self) -> "MediaAssetRegistration":
        if self.hls_master_key != f"media/{self.job_id}/hls/master.m3u8":
            raise ValueError("hls_master_key must be the job's master playlist")
        return self


# Records a finished media asset. Answers 422 when the id is not the job id, and 409 when the job is
# already registered for another title.
@router.put("/media-assets/{asset_id}")
async def put_media_asset(
    asset_id: UUID,
    body: MediaAssetRegistration,
    session: Annotated[AsyncSession, Depends(db_manager.get_session)],
) -> dict[str, str]:
    if asset_id != body.job_id:
        raise HTTPException(status_code=422, detail="Asset id must be the job")
    if not await MediaAssetRepository(session).add(**body.model_dump()):
        raise HTTPException(status_code=409, detail="This job is registered for another title")
    return {"status": "registered"}
