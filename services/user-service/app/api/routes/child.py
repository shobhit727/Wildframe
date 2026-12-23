"""User-service child account routes - creation and parent linking."""

import logging
from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from app.api.routes import (
    Principal,
    assert_body_subject_is_caller,
    get_current_principal,
    get_current_user_id,
    require_self,
)
from app.core.database import get_db_session
from app.models.child_account import ChildAccount
from app.schemas.child import ChildAccountCreate, ChildAccountResponse

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/child-accounts", tags=["child-accounts"])

# Children one account may ever name, cancelled and declined requests included.
MAX_CHILDREN_PER_REQUESTER = 10
# Times a child can decline one requester before that requester is never shown to them again.
MAX_DECLINES_PER_PAIR = 2
# Page size of the child's incoming list; the rest is reached with ``offset``.
MAX_INCOMING = 5

# Lock order for every state change of a link: first the requester's advisory lock (only
# creation needs it), then the link row (``FOR UPDATE``). A transaction never takes them
# the other way round, so they cannot deadlock.


@router.post("", response_model=ChildAccountResponse, status_code=status.HTTP_201_CREATED)
async def create_child_account(
    request: ChildAccountCreate,
    parent_id: Annotated[UUID, Depends(get_current_user_id)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
) -> ChildAccountResponse:
    """Request a link to a child; the caller becomes the pending parent.

    The link is created pending (``confirmed_at`` is null). It counts only once the child
    (or an admin) confirms it, so nobody can attach themselves to an arbitrary user.

    The answer depends only on the caller's own requests: it never says whether the child
    account exists, is linked to someone else, or has declined or blocked the caller.
    """
    assert_body_subject_is_caller(request.parent_user_id, parent_id)
    if request.child_user_id == parent_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="A user cannot be their own child"
        )
    # Serialize one requester's creations so the cap cannot be passed concurrently.
    if db.get_bind().dialect.name == "postgresql":
        await db.execute(
            select(func.pg_advisory_xact_lock(func.hashtextextended(str(parent_id), 0)))
        )
    stmt = (
        select(ChildAccount)
        .where(
            ChildAccount.child_user_id == request.child_user_id,
            ChildAccount.parent_user_id == parent_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    record = (await db.execute(stmt)).scalar_one_or_none()
    if record is not None and record.is_active:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Child already linked")
    if record is None:
        count = await db.scalar(
            select(func.count())
            .select_from(ChildAccount)
            .where(ChildAccount.parent_user_id == parent_id)
        )
        if (count or 0) >= MAX_CHILDREN_PER_REQUESTER:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail="Too many link requests"
            )
        record = ChildAccount(child_user_id=request.child_user_id, parent_user_id=parent_id)
        db.add(record)
    else:  # the requester cancelled earlier and asks again
        record.is_active = True
        record.created_at = datetime.now(UTC)
        if record.blocked_at is None and record.decline_count < MAX_DECLINES_PER_PAIR:
            record.declined_at = None
    record.relationship = request.relationship
    record.verification_method = request.verification_method
    record.parental_consent_verified = False
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Child already linked")
    await db.refresh(record)
    logger.info(f"Child link requested: child={request.child_user_id} parent={parent_id}")
    return ChildAccountResponse.model_validate(record)


async def _get_link(db: AsyncSession, link_id: UUID) -> ChildAccount:
    """Load a link for a state change, holding its row lock until the transaction ends."""
    result = await db.execute(
        select(ChildAccount)
        .where(ChildAccount.id == link_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    record = result.scalar_one_or_none()
    if not record:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Child account not found")
    return record


@router.post("/{child_id}/confirm", response_model=ChildAccountResponse)
async def confirm_child_link(
    child_id: UUID,
    principal: Annotated[Principal, Depends(get_current_principal)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
) -> ChildAccountResponse:
    """Activate a pending link. Only the linked child or an admin may confirm."""
    record = await _get_link(db, child_id)
    if record.child_user_id != principal.user_id and not principal.is_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the linked child or an admin can confirm",
        )
    if record.declined_at is not None or record.blocked_at is not None or not record.is_active:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Child account not found")
    if record.confirmed_at is None:
        record.confirmed_at = datetime.now(UTC)
        try:
            await db.commit()
        except IntegrityError:
            # The child already has a different confirmed link (unique partial index).
            await db.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT, detail="Child already has a confirmed link"
            )
    await db.refresh(record)
    return ChildAccountResponse.model_validate(record)


@router.delete("/{child_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_child_link(
    child_id: UUID,
    principal: Annotated[Principal, Depends(get_current_principal)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
) -> None:
    """Decline or cancel a link. Child or admin any time; the requesting parent only while pending.

    A pending request is never erased, so that declines and cancellations keep counting.
    """
    record = await _get_link(db, child_id)
    is_pending_parent = record.parent_user_id == principal.user_id and record.confirmed_at is None
    if (
        record.child_user_id != principal.user_id
        and not principal.is_admin
        and not is_pending_parent
    ):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not authorized")
    if record.confirmed_at is not None:
        await db.delete(record)
    elif is_pending_parent:
        record.is_active = False
    elif record.declined_at is None:
        record.declined_at = datetime.now(UTC)
        record.decline_count += 1
        flag_modified(record, "updated_at")  # the requester must not see that anything changed
    await db.commit()


@router.post("/{child_id}/block", status_code=status.HTTP_204_NO_CONTENT)
async def block_requester(
    child_id: UUID,
    principal: Annotated[Principal, Depends(get_current_principal)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
) -> None:
    """Block the requester behind this link for good. Only the named child or an admin."""
    record = await _get_link(db, child_id)
    if record.child_user_id != principal.user_id and not principal.is_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the linked child or an admin can block",
        )
    now = datetime.now(UTC)
    record.blocked_at = record.blocked_at or now
    record.declined_at = record.declined_at or now
    record.confirmed_at = None
    record.parental_consent_verified = False
    record.verified_at = None
    flag_modified(record, "updated_at")
    await db.commit()


@router.post("/{child_id}/verify", response_model=ChildAccountResponse)
async def verify_parental_consent(
    child_id: UUID,
    principal: Annotated[Principal, Depends(get_current_principal)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
) -> ChildAccountResponse:
    """Record verified parental consent. Admin-only: a parent cannot self-verify."""
    if not principal.is_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Only an admin can verify consent"
        )
    record = await _get_link(db, child_id)
    if (
        record.confirmed_at is None
        or record.declined_at is not None
        or record.blocked_at is not None
        or not record.is_active
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="Link is pending child confirmation"
        )
    record.parental_consent_verified = True
    record.verified_at = datetime.now(UTC)
    await db.commit()
    await db.refresh(record)
    return ChildAccountResponse.model_validate(record)


@router.get("/{user_id}/incoming", response_model=list[ChildAccountResponse])
async def list_incoming_links(
    user_id: UUID,
    _caller: Annotated[UUID, Depends(require_self)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
    response: Response,
    limit: Annotated[int, Query(ge=1, le=MAX_INCOMING)] = MAX_INCOMING,
    offset: Annotated[int, Query(ge=0, le=1_000_000)] = 0,
) -> list[ChildAccountResponse]:
    """List link requests that name the caller as the child, so they can confirm or decline.

    ``X-Total-Count`` carries the number of requests, so a child can page through all of
    them: strangers' requests cannot hide the real parent's.
    """
    visible = (
        ChildAccount.child_user_id == user_id,
        ChildAccount.is_active.is_(True),
        ChildAccount.declined_at.is_(None),
    )
    total = await db.scalar(select(func.count()).select_from(ChildAccount).where(*visible))
    response.headers["X-Total-Count"] = str(total or 0)
    stmt = (
        select(ChildAccount)
        .where(*visible)
        # Confirmed link first, then the oldest pending requests.
        .order_by(ChildAccount.confirmed_at.is_(None), ChildAccount.created_at, ChildAccount.id)
        .limit(limit)
        .offset(offset)
    )
    result = await db.execute(stmt)
    return [ChildAccountResponse.model_validate(r) for r in result.scalars().all()]


@router.get("/{user_id}", response_model=list[ChildAccountResponse])
async def list_children(
    user_id: UUID,
    _caller: Annotated[UUID, Depends(require_self)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
) -> list[ChildAccountResponse]:
    """List the caller's own links (pending ones have ``confirmed_at`` null)."""
    stmt = select(ChildAccount).where(
        ChildAccount.parent_user_id == user_id, ChildAccount.is_active.is_(True)
    )
    result = await db.execute(stmt)
    records = result.scalars().all()
    return [ChildAccountResponse.model_validate(r) for r in records]
