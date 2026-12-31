"""Contracted-creator access: invite, suspend, end, and the upload check."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app import studio_access
from app.models import (
    CreatorAccessEvent,
    CreatorAccount,
    CreatorInvitation,
    InvitationStatus,
    Studio,
    StudioStatus,
)

NOT_INVITED = "not_invited"


async def _account(db: AsyncSession, user_id: UUID) -> CreatorAccount | None:
    stmt = select(CreatorAccount).where(CreatorAccount.user_id == user_id)
    return (await db.execute(stmt)).scalar_one_or_none()


async def access_status(db: AsyncSession, user_id: UUID) -> str:
    """``active``, ``suspended``, ``ended`` or ``not_invited``.

    ``active`` also needs the studio of the invitation to be active and the user
    still to be one of its members who may upload.
    """
    invitation = await db.get(CreatorInvitation, user_id)
    if invitation is None:
        return NOT_INVITED
    if invitation.status is InvitationStatus.ACTIVE:
        account = await _account(db, user_id)
        if account is not None and not account.is_active:
            return InvitationStatus.SUSPENDED.value
        studio = await db.get(Studio, user_id, populate_existing=True)
        if studio is not None and studio.status is StudioStatus.SUSPENDED:
            return InvitationStatus.SUSPENDED.value
        if await studio_access.decide(db, user_id, user_id, "edit_content") is None:
            return InvitationStatus.ENDED.value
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


async def locked_invitation(db: AsyncSession, user_id: UUID) -> CreatorInvitation | None:
    """The invitation, row-locked until the transaction ends.

    Onboarding and every change take this lock, so an account cannot be created
    active while it is being suspended.
    """
    return await db.get(CreatorInvitation, user_id, with_for_update=True, populate_existing=True)


async def _insert(db: AsyncSession, invitation: CreatorInvitation) -> bool:
    """Insert the first row; False when another request just did."""
    db.add(invitation)
    try:
        await db.flush()
    except IntegrityError:
        await db.rollback()
        return False
    return True


async def invite(
    db: AsyncSession,
    user_id: UUID,
    contract_reference: str,
    actor_id: UUID,
    studio_name: str = "",
    country: str = "",
) -> CreatorInvitation:
    """Invite an account, or restore it under a (new) contract. Idempotent."""
    invitation = await locked_invitation(db, user_id)
    if invitation is None:
        invitation = CreatorInvitation(user_id=user_id, contract_reference=contract_reference)
        if not await _insert(db, invitation):
            return await invite(db, user_id, contract_reference, actor_id, studio_name, country)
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
        studio_name = studio_name or account.display_name
        country = country or account.region_code
    # The studio is locked before the account row, as an inbound suspension does.
    await studio_access.found_studio(
        db, user_id, contract_reference, actor_id, studio_name, country
    )
    if account is not None:
        account.is_active = True
    _record(db, invitation, "invited", actor_id)
    await db.commit()
    return invitation


async def stop(
    db: AsyncSession, user_id: UUID, status: InvitationStatus, actor_id: UUID, reason: str
) -> CreatorInvitation | None:
    """Suspend or end an account. Published titles are not touched.

    A suspension applies to any account, invited or not and ended or not, and
    stops payout accrual; what was already accrued stays in the ledger. Ending
    needs an invitation (None without one) and leaves accrual alone, because an
    ended contract may still be owed money.
    """
    invitation = await locked_invitation(db, user_id)
    created = invitation is None
    if invitation is None:
        if status is not InvitationStatus.SUSPENDED:
            return None
        invitation = CreatorInvitation(user_id=user_id, contract_reference="", status=status)
        if not await _insert(db, invitation):
            return await stop(db, user_id, status, actor_id, reason)
    changed = created or invitation.status is not status
    # A suspended contract can be ended; an ended one can only be suspended.
    invitation.status = status
    # The studio is locked before the account row, as an inbound suspension does.
    if await studio_access.stop_studio(db, user_id, StudioStatus(status.value), actor_id):
        changed = True
    if status is InvitationStatus.SUSPENDED:
        account = await _account(db, user_id)
        if account is not None and account.is_active:
            account.is_active = False
            changed = True
    if changed:
        _record(db, invitation, status.value, actor_id, reason)
    await db.commit()
    return invitation


async def uninvited_accounts(db: AsyncSession) -> list[CreatorAccount]:
    """Creator accounts with no invitation: they cannot upload until invited."""
    stmt = (
        select(CreatorAccount)
        .where(CreatorAccount.user_id.not_in(select(CreatorInvitation.user_id)))
        .order_by(CreatorAccount.created_at)
    )
    return list((await db.execute(stmt)).scalars())
