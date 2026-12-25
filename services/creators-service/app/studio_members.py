"""Invitations and membership changes.

Every change locks the studio row first and reads the actor and the owners
again under that lock, so a studio always keeps at least one owner.
"""

import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app import studio_access
from app.models import (
    MemberStatus,
    StudioInvitation,
    StudioMember,
    StudioRole,
    StudioStatus,
    StudioTitleGrant,
)

INVITATION_LIFETIME = timedelta(hours=72)


class StudioError(Exception):
    """A refusal, with the HTTP status that says it."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _email_hash(email: str) -> str:
    return _hash(email.strip().lower())


async def _lock_as_owner(db: AsyncSession, studio_id: UUID, actor_id: UUID) -> None:
    await studio_access.locked_studio(db, studio_id)
    if await studio_access.decide(db, actor_id, studio_id, "manage_members") is None:
        raise StudioError(403, "not allowed")


async def _has_owner(db: AsyncSession, studio_id: UUID) -> bool:
    stmt = select(func.count()).where(
        StudioMember.studio_id == studio_id,
        StudioMember.role == StudioRole.OWNER,
        StudioMember.status == MemberStatus.ACTIVE,
    )
    return (await db.execute(stmt)).scalar_one() > 0


async def _revoke_invitations_by(db: AsyncSession, studio_id: UUID, user_id: UUID) -> None:
    await db.execute(
        update(StudioInvitation)
        .where(
            StudioInvitation.studio_id == studio_id,
            StudioInvitation.invited_by == user_id,
            StudioInvitation.accepted_at.is_(None),
            StudioInvitation.revoked_at.is_(None),
        )
        .values(revoked_at=_now())
    )


async def _set_grants(db: AsyncSession, member: StudioMember, content_ids: list[UUID]) -> None:
    await db.execute(
        delete(StudioTitleGrant).where(
            StudioTitleGrant.studio_id == member.studio_id,
            StudioTitleGrant.user_id == member.user_id,
        )
    )
    for content_id in set(content_ids):
        db.add(
            StudioTitleGrant(
                studio_id=member.studio_id, user_id=member.user_id, content_id=content_id
            )
        )


async def grants(db: AsyncSession, studio_id: UUID) -> dict[UUID, list[UUID]]:
    stmt = select(StudioTitleGrant).where(StudioTitleGrant.studio_id == studio_id)
    found: dict[UUID, list[UUID]] = {}
    for row in (await db.execute(stmt)).scalars():
        found.setdefault(row.user_id, []).append(row.content_id)
    return found


async def invite(
    db: AsyncSession,
    studio_id: UUID,
    actor_id: UUID,
    email: str,
    role: StudioRole,
    all_titles: bool | None,
    source_ip: str = "",
) -> tuple[StudioInvitation, str]:
    """Invite an address. No account is looked up, so the answer is always alike.

    Returns the invitation and its token, which is not stored and cannot be
    shown again. An earlier open invitation of the same address is withdrawn.
    """
    await _lock_as_owner(db, studio_id, actor_id)
    studio = await studio_access.locked_studio(db, studio_id)
    if studio is None or studio.status is not StudioStatus.ACTIVE:
        raise StudioError(403, "the studio is not active")
    if role is StudioRole.OWNER:
        all_titles = True
    elif all_titles is None:
        all_titles = role is not StudioRole.UPLOADER
    email_hash = _email_hash(email)
    await db.execute(
        update(StudioInvitation)
        .where(
            StudioInvitation.studio_id == studio_id,
            StudioInvitation.email_hash == email_hash,
            StudioInvitation.accepted_at.is_(None),
            StudioInvitation.revoked_at.is_(None),
        )
        .values(revoked_at=_now())
    )
    token = secrets.token_urlsafe(32)
    invitation = StudioInvitation(
        studio_id=studio_id,
        email_hash=email_hash,
        role=role,
        all_titles=all_titles,
        token_hash=_hash(token),
        expires_at=_now() + INVITATION_LIFETIME,
        invited_by=actor_id,
    )
    db.add(invitation)
    await db.flush()
    studio_access.record(
        db, studio_id, actor_id, "member.invited", "invitation", invitation.id, "ok", source_ip
    )
    await db.commit()
    return invitation, token


async def accept(
    db: AsyncSession, token: str, user_id: UUID, email: str, source_ip: str = ""
) -> StudioMember:
    """Join with a token, once, in time, and only from the invited address."""
    invalid = StudioError(404, "invitation not valid")
    by_token = select(StudioInvitation).where(StudioInvitation.token_hash == _hash(token))
    found = (await db.execute(by_token)).scalar_one_or_none()
    if found is None:
        raise invalid
    studio = await studio_access.locked_studio(db, found.studio_id)
    # Read again under the studio lock: another request may just have used it.
    invitation = (
        await db.execute(by_token.with_for_update().execution_options(populate_existing=True))
    ).scalar_one()
    if (
        studio is None
        or studio.status is not StudioStatus.ACTIVE
        or invitation.accepted_at is not None
        or invitation.revoked_at is not None
        or invitation.expires_at <= _now()
        or invitation.email_hash != _email_hash(email)
    ):
        raise invalid
    member = await db.get(StudioMember, (studio.id, user_id), populate_existing=True)
    if member is not None and member.status is MemberStatus.ACTIVE:
        # Never changes a role: that would let an invitation demote the last owner.
        raise StudioError(409, "already a member")
    if member is None:
        member = StudioMember(studio_id=studio.id, user_id=user_id)
        db.add(member)
    member.role = invitation.role
    member.all_titles = invitation.all_titles
    member.status = MemberStatus.ACTIVE
    await _set_grants(db, member, [])
    invitation.accepted_at = _now()
    studio_access.record(
        db, studio.id, user_id, "member.joined", "member", user_id, "ok", source_ip
    )
    await db.commit()
    return member


async def _locked_member(db: AsyncSession, studio_id: UUID, user_id: UUID) -> StudioMember:
    member = await db.get(StudioMember, (studio_id, user_id), populate_existing=True)
    if member is None or member.status is not MemberStatus.ACTIVE:
        raise StudioError(404, "member not found")
    return member


async def change(
    db: AsyncSession,
    studio_id: UUID,
    actor_id: UUID,
    user_id: UUID,
    role: StudioRole | None,
    all_titles: bool | None,
    content_ids: list[UUID] | None,
    source_ip: str = "",
) -> StudioMember:
    """Change a member's role or titles."""
    await _lock_as_owner(db, studio_id, actor_id)
    member = await _locked_member(db, studio_id, user_id)
    if role is not None:
        member.role = role
    if all_titles is not None:
        member.all_titles = all_titles
    if member.role is StudioRole.OWNER:
        member.all_titles = True
        content_ids = []
    else:
        await _revoke_invitations_by(db, studio_id, user_id)
    if member.all_titles:
        content_ids = []
    if content_ids is not None:
        await _set_grants(db, member, content_ids)
    await db.flush()
    if not await _has_owner(db, studio_id):
        await db.rollback()
        raise StudioError(409, "a studio needs at least one owner")
    studio_access.record(
        db, studio_id, actor_id, "member.changed", "member", user_id, "ok", source_ip
    )
    await db.commit()
    return member


async def remove(
    db: AsyncSession, studio_id: UUID, actor_id: UUID, user_id: UUID, source_ip: str = ""
) -> None:
    await _lock_as_owner(db, studio_id, actor_id)
    member = await _locked_member(db, studio_id, user_id)
    member.status = MemberStatus.REMOVED
    await _set_grants(db, member, [])
    await _revoke_invitations_by(db, studio_id, user_id)
    await db.flush()
    if not await _has_owner(db, studio_id):
        await db.rollback()
        raise StudioError(409, "a studio needs at least one owner")
    studio_access.record(
        db, studio_id, actor_id, "member.removed", "member", user_id, "ok", source_ip
    )
    await db.commit()


async def set_two_person_approval(
    db: AsyncSession, studio_id: UUID, actor_id: UUID, wanted: bool, source_ip: str = ""
) -> None:
    await _lock_as_owner(db, studio_id, actor_id)
    studio = await studio_access.locked_studio(db, studio_id)
    assert studio is not None  # the owner check found it
    studio.two_person_approval = wanted
    action = f"settings.two_person_approval.{'on' if wanted else 'off'}"
    studio_access.record(db, studio_id, actor_id, action, "studio", studio_id, "ok", source_ip)
    await db.commit()
