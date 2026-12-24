"""Contracted-creator access: invite, suspend, end, and the upload check."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import CreatorAccessEvent, CreatorAccount, CreatorInvitation, InvitationStatus

NOT_INVITED = "not_invited"


async def _account(db: AsyncSession, user_id: UUID) -> CreatorAccount | None:
    stmt = select(CreatorAccount).where(CreatorAccount.user_id == user_id)
    return (await db.execute(stmt)).scalar_one_or_none()


async def access_status(db: AsyncSession, user_id: UUID) -> str:
    """``active``, ``suspended``, ``ended`` or ``not_invited``."""
    invitation = await db.get(CreatorInvitation, user_id)
    if invitation is None:
        return NOT_INVITED
    if invitation.status is InvitationStatus.ACTIVE:
        account = await _account(db, user_id)
        if account is not None and not account.is_active:
            return InvitationStatus.SUSPENDED.value
    return invitation.status.value


def _record(db, invitation, action: str, actor_id: UUID, reason: str = "") -> None:
    db.add(
        CreatorAccessEvent(
            user_id=invitation.user_id,
            action=action,
            actor_id=actor_id,
            contract_reference=invitation.contract_reference,
            reason=reason,
        )
    )


async def invite(
    db: AsyncSession, user_id: UUID, contract_reference: str, actor_id: UUID
) -> CreatorInvitation:
    """Invite an account, or restore it under a (new) contract. Idempotent."""
    invitation = await db.get(CreatorInvitation, user_id, with_for_update=True)
    if invitation is None:
        invitation = CreatorInvitation(user_id=user_id, contract_reference=contract_reference)
        db.add(invitation)
    elif (
        invitation.status is InvitationStatus.ACTIVE
        and invitation.contract_reference == contract_reference
        and await access_status(db, user_id) == InvitationStatus.ACTIVE.value
    ):
        return invitation
    invitation.status = InvitationStatus.ACTIVE
    invitation.contract_reference = contract_reference
    account = await _account(db, user_id)
    if account is not None:
        account.is_active = True
    _record(db, invitation, "invited", actor_id)
    await db.commit()
    return invitation


async def stop(
    db: AsyncSession, user_id: UUID, status: InvitationStatus, actor_id: UUID, reason: str
) -> CreatorInvitation | None:
    """Suspend or end an invitation; None when the account was never invited.

    Published titles are not touched. A suspension also stops payout accrual;
    an ended contract may still be owed money, so it does not.
    """
    invitation = await db.get(CreatorInvitation, user_id, with_for_update=True)
    if invitation is None:
        return None
    # Ended is final until a new invitation; repeating an action records nothing.
    if invitation.status is status or invitation.status is InvitationStatus.ENDED:
        return invitation
    invitation.status = status
    if status is InvitationStatus.SUSPENDED:
        account = await _account(db, user_id)
        if account is not None:
            account.is_active = False
    _record(db, invitation, status.value, actor_id, reason)
    await db.commit()
    return invitation
