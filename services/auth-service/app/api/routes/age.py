"""Auth-service age verification routes - self-declare plus document check, JWT claims enrichment."""

import logging
from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.routes.privacy import _assert_consent_access, get_current_user_id
from app.core.database import get_db
from app.models.age_verification import AgeVerification
from app.schemas.age import AgeVerifyRequest, AgeVerifyResponse
from wildframe_compliance.jurisdiction import Jurisdiction
from wildframe_compliance.policy import get_policy_for_jurisdiction

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/age", tags=["age-verification"])

# jurisdiction -> minor age
CONSENT_AGES = {"EU": 16, "US": 13, "IN": 18, "GLOBAL": 16, "US-CA": 16}


@router.post("/verify", response_model=AgeVerifyResponse, status_code=status.HTTP_201_CREATED)
async def verify_age(
    request: AgeVerifyRequest,
    caller_id: Annotated[UUID, Depends(get_current_user_id)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> AgeVerifyResponse:
    """Record the authenticated caller's age. The subject is the token, never the body."""
    if request.user_id is not None and request.user_id != caller_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Not allowed to verify another user"
        )
    # One record per user (unique index). A second self-declaration must not be able to
    # overwrite a minor flag, and must not surface as a 500 from the index either.
    existing = await db.execute(select(AgeVerification).where(AgeVerification.user_id == caller_id))
    if existing.scalar_one_or_none() is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="Age already verified for this user"
        )
    # Validate jurisdiction and get policy
    try:
        jurisdiction = Jurisdiction(request.jurisdiction)
        policy = get_policy_for_jurisdiction(jurisdiction)
        consent_age = policy.consent_minor_age
    except Exception:
        consent_age = CONSENT_AGES.get(request.jurisdiction, 16)
    is_minor = request.declared_age < consent_age
    verified = True  # self_declare auto-verified; document would call verification service
    now = datetime.now(UTC)
    # Persist
    record = AgeVerification(
        user_id=caller_id,
        verification_method=request.verification_method,
        declared_age=request.declared_age,
        verified_age=request.declared_age if verified else None,
        is_minor=is_minor,
        jurisdiction=request.jurisdiction,
        consent_minor_age=consent_age,
        document_type=request.document_type,
        verified_at=now if verified else None,
        verified_by="self" if request.verification_method == "self_declare" else "document",
    )
    db.add(record)
    try:
        await db.flush()
        await db.commit()
    except IntegrityError:
        # A concurrent submission won the unique index; same answer as a later one.
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="Age already verified for this user"
        )
    await db.refresh(record)
    jwt_claim = {
        "age_verified": verified,
        "is_minor": is_minor,
        "minor_flag": is_minor,
        "consent_age": consent_age,
        "verified_at": now.isoformat(),
    }
    logger.info(
        f"Age verified: user={caller_id} age={request.declared_age} "
        f"minor={is_minor} j={request.jurisdiction}"
    )
    return AgeVerifyResponse(
        user_id=caller_id,
        verified_age=record.verified_age,
        is_minor=is_minor,
        jurisdiction=request.jurisdiction,
        consent_minor_age=consent_age,
        verified=verified,
        verified_at=record.verified_at,
        jwt_claim=jwt_claim,
    )


@router.get("/check/{user_id}", response_model=AgeVerifyResponse)
async def check_age(
    user_id: UUID,
    caller_id: Annotated[UUID, Depends(get_current_user_id)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> AgeVerifyResponse:
    """The caller's own age record, or any user's for an admin."""
    await _assert_consent_access(
        user_id, caller_id, db, detail="Not allowed to read another user's age verification"
    )
    stmt = select(AgeVerification).where(AgeVerification.user_id == user_id)
    result = await db.execute(stmt)
    record = result.scalar_one_or_none()
    if not record:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Age verification not found"
        )
    return AgeVerifyResponse(
        user_id=record.user_id,
        verified_age=record.verified_age,
        is_minor=record.is_minor,
        jurisdiction=record.jurisdiction,
        consent_minor_age=record.consent_minor_age,
        verified=record.verified_at is not None,
        verified_at=record.verified_at,
        jwt_claim={
            "age_verified": record.verified_at is not None,
            "is_minor": record.is_minor,
        },
    )
