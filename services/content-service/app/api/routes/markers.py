"""Editor routes for skip markers, open to whoever may approve a version."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.routes import get_admin_identity
from app.core.database import db_manager
from app.schemas.markers import MarkersRequest, MarkersResponse
from app.services.markers import PastTheEnd, read_markers, set_markers

router = APIRouter(prefix="/api/v1/title-versions", tags=["content"])

Session = Annotated[AsyncSession, Depends(db_manager.get_session)]
Admin = Annotated[str, Depends(get_admin_identity)]


@router.get("/{upload_id}/markers", response_model=MarkersResponse)
async def get_title_markers(upload_id: UUID, admin_id: Admin, session: Session):
    try:
        return await read_markers(session, upload_id)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.put("/{upload_id}/markers", response_model=MarkersResponse)
async def put_title_markers(
    upload_id: UUID, request: MarkersRequest, admin_id: Admin, session: Session
):
    """Set all recap, intro and credits times of one version; ``[]`` clears them."""
    try:
        return await set_markers(session, upload_id, request.markers, UUID(admin_id))
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except PastTheEnd as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc
