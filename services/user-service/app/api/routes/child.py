"""User-service child account routes - creation and parent linking."""

import logging
from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.routes import assert_body_subject_is_caller, get_current_user_id, require_self
from app.core.database import get_db_session
from app.models.child_account import ChildAccount
from app.schemas.child import ChildAccountCreate, ChildAccountResponse

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/child-accounts", tags=["child-accounts"])


@router.post("", response_model=ChildAccountResponse, status_code=status.HTTP_201_CREATED)
async def create_child_account(
    request: ChildAccountCreate,
    parent_id: Annotated[UUID, Depends(get_current_user_id)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
) -> ChildAccountResponse:
    """Link a child to the authenticated caller, who becomes the parent."""
    assert_body_subject_is_caller(request.parent_user_id, parent_id)
    if request.child_user_id == parent_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="A user cannot be their own child"
        )
    # Check not already linked
    stmt = select(ChildAccount).where(ChildAccount.child_user_id == request.child_user_id)
    result = await db.execute(stmt)
    if result.scalar_one_or_none():
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Child already linked")
    record = ChildAccount(
        child_user_id=request.child_user_id,
        parent_user_id=parent_id,
        relationship=request.relationship,
        verification_method=request.verification_method,
        parental_consent_verified=False,
    )
    db.add(record)
    await db.flush()
    await db.commit()
    await db.refresh(record)
    logger.info(f"Child account created: child={request.child_user_id} parent={parent_id}")
    return ChildAccountResponse.model_validate(record)


@router.post("/{child_id}/verify", response_model=ChildAccountResponse)
async def verify_parental_consent(
    child_id: UUID,
    caller_id: Annotated[UUID, Depends(get_current_user_id)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
) -> ChildAccountResponse:
    stmt = select(ChildAccount).where(ChildAccount.id == child_id)
    result = await db.execute(stmt)
    record = result.scalar_one_or_none()
    if not record:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Child account not found")
    if record.parent_user_id != caller_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Only the linked parent can verify"
        )
    record.parental_consent_verified = True
    record.verified_at = datetime.now(UTC)
    await db.commit()
    await db.refresh(record)
    return ChildAccountResponse.model_validate(record)


@router.get("/{user_id}", response_model=list[ChildAccountResponse])
async def list_children(
    user_id: UUID,
    _caller: Annotated[UUID, Depends(require_self)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
) -> list[ChildAccountResponse]:
    """List the caller's own children; the path id must be the caller (parents only)."""
    parent_id = user_id
    stmt = select(ChildAccount).where(
        ChildAccount.parent_user_id == parent_id, ChildAccount.is_active.is_(True)
    )
    result = await db.execute(stmt)
    records = result.scalars().all()
    return [ChildAccountResponse.model_validate(r) for r in records]
