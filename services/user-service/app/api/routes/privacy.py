"""User-service privacy routes - consent collection and preference center."""

import logging
from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.routes import (
    assert_body_subject_is_caller,
    get_current_user_id,
    require_self_or_admin,
)
from app.core.database import get_db
from app.models.privacy import UserConsentRecord
from app.repositories.privacy import UserConsentRepository
from app.schemas.privacy import ConsentRecordCreate, ConsentRecordResponse, PreferenceCenterResponse

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/privacy", tags=["privacy"])


async def get_consent_repo(db: Annotated[AsyncSession, Depends(get_db)]) -> UserConsentRepository:
    return UserConsentRepository(db)


@router.post("/consent", response_model=ConsentRecordResponse, status_code=status.HTTP_201_CREATED)
async def create_consent(
    request: ConsentRecordCreate,
    caller_id: Annotated[UUID, Depends(get_current_user_id)],
    repo: Annotated[UserConsentRepository, Depends(get_consent_repo)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> ConsentRecordResponse:
    assert_body_subject_is_caller(request.user_id, caller_id)
    existing = await repo.get_by_user_type_jurisdiction(
        caller_id, request.consent_type, request.jurisdiction
    )
    if existing:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Consent already exists")
    consent = UserConsentRecord(
        user_id=caller_id,
        consent_type=request.consent_type,
        jurisdiction=request.jurisdiction,
        granted=request.granted,
        granted_at=datetime.now(UTC) if request.granted else None,
        version=request.version,
        ip_address=request.ip_address,
        user_agent=request.user_agent,
        consent_metadata=request.consent_metadata,
    )
    created = await repo.create(consent)
    await db.commit()
    await db.refresh(created)
    return ConsentRecordResponse.model_validate(created)


@router.get("/consent", response_model=list[ConsentRecordResponse])
async def list_consent(
    subject_id: Annotated[UUID, Depends(require_self_or_admin)],
    repo: Annotated[UserConsentRepository, Depends(get_consent_repo)],
    user_id: UUID | None = None,
) -> list[ConsentRecordResponse]:
    """The caller's consent records; ``user_id`` is optional and needs admin if not the caller."""
    records = await repo.get_by_user(subject_id)
    return [ConsentRecordResponse.model_validate(r) for r in records]


@router.get("/preferences", response_model=PreferenceCenterResponse)
async def get_preferences(
    subject_id: Annotated[UUID, Depends(require_self_or_admin)],
    repo: Annotated[UserConsentRepository, Depends(get_consent_repo)],
    user_id: UUID | None = None,
) -> PreferenceCenterResponse:
    records = await repo.get_by_user(subject_id)
    return PreferenceCenterResponse(
        user_id=subject_id,
        consent_records=[ConsentRecordResponse.model_validate(r) for r in records],
        available_consent_types={
            "marketing": "Marketing communications",
            "analytics": "Analytics and usage tracking",
            "profiling": "Automated profiling",
            "cookies": "Non-essential cookies",
        },
    )
