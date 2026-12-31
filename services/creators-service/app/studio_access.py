"""Who may do what in a studio. The one place that answers it."""

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    MemberStatus,
    Studio,
    StudioAuditEvent,
    StudioMember,
    StudioRole,
    StudioStatus,
    StudioTitleGrant,
)

_O, _P, _U, _A, _F = (
    StudioRole.OWNER,
    StudioRole.PUBLISHER,
    StudioRole.UPLOADER,
    StudioRole.ANALYST,
    StudioRole.FINANCE,
)

#: action -> roles that may take it.
ROLES: dict[str, frozenset[StudioRole]] = {
    "view_titles": frozenset({_O, _P, _U, _A}),
    "view_title_names": frozenset({_O, _P, _U, _A, _F}),
    "edit_content": frozenset({_O, _P, _U}),  # drafts, uploads, artwork, subtitles
    "release": frozenset({_O, _P}),  # submit for review, set release, make screeners
    "view_stats": frozenset({_O, _P, _A, _F}),
    "view_earnings": frozenset({_O, _F}),
    "change_payout": frozenset({_O}),
    "propose_payout": frozenset({_O, _F}),
    "manage_members": frozenset({_O}),  # members, roles, support access, settings
    "view_log": frozenset({_O}),
    "answer_notices": frozenset({_O, _P}),
}

#: Refused unless the studio is active.
NEEDS_ACTIVE_STUDIO = frozenset({"edit_content", "release", "change_payout", "propose_payout"})

#: Always about one title: a member with a title list is refused when none is named.
NEEDS_TITLE = frozenset({"view_titles", "view_title_names", "release", "view_stats"})


async def decide(
    db: AsyncSession,
    user_id: UUID,
    studio_id: UUID,
    action: str,
    content_id: UUID | None = None,
) -> StudioMember | None:
    """The caller's membership when the action is allowed, else None.

    creators-service does not know which studio owns a title, so ``studio_id``
    must be the one stored on the title, never one taken from a request.
    """
    if action not in ROLES:
        return None
    studio = await db.get(Studio, studio_id, populate_existing=True)
    member = await db.get(StudioMember, (studio_id, user_id), populate_existing=True)
    if studio is None or member is None or member.status is not MemberStatus.ACTIVE:
        return None
    if member.role not in ROLES[action]:
        return None
    if action in NEEDS_ACTIVE_STUDIO and studio.status is not StudioStatus.ACTIVE:
        return None
    if not member.all_titles:
        if content_id is None:
            return None if action in NEEDS_TITLE else member
        if await db.get(StudioTitleGrant, (studio_id, user_id, content_id)) is None:
            return None
    return member


def record(
    db: AsyncSession,
    studio_id: UUID,
    actor_id: UUID,
    action: str,
    object_type: str = "",
    object_id: UUID | None = None,
    outcome: str = "ok",
    source_ip: str = "",
) -> None:
    """Add a log row to the caller's transaction."""
    db.add(
        StudioAuditEvent(
            studio_id=studio_id,
            actor_id=actor_id,
            action=action,
            object_type=object_type,
            object_id=object_id,
            outcome=outcome,
            source_ip=source_ip,
        )
    )


async def locked_studio(db: AsyncSession, studio_id: UUID) -> Studio | None:
    """The studio, row-locked until the transaction ends.

    Every change to its status or members takes this lock first.
    """
    return await db.get(Studio, studio_id, with_for_update=True, populate_existing=True)


async def found_studio(
    db: AsyncSession,
    user_id: UUID,
    contract_reference: str,
    actor_id: UUID,
    name: str = "",
    country: str = "",
) -> None:
    """Create, or reactivate, the studio of a staff invitation.

    The invited user is made its owner only when it has none: members decided by
    the studio's owners are left as they are.
    """
    studio = await locked_studio(db, user_id)
    if studio is None:
        studio = Studio(id=user_id, name=name, country=country)
        db.add(studio)
    studio.status = StudioStatus.ACTIVE
    studio.contract_reference = contract_reference
    studio.name = name or studio.name
    studio.country = country or studio.country
    await db.flush()
    owners = select(func.count()).where(
        StudioMember.studio_id == user_id,
        StudioMember.role == StudioRole.OWNER,
        StudioMember.status == MemberStatus.ACTIVE,
    )
    if (await db.execute(owners)).scalar_one():
        record(db, user_id, actor_id, "studio.invited", "studio", user_id)
        return
    member = await db.get(StudioMember, (user_id, user_id), populate_existing=True)
    if member is None:
        member = StudioMember(studio_id=user_id, user_id=user_id)
        db.add(member)
    member.role = StudioRole.OWNER
    member.all_titles = True
    member.status = MemberStatus.ACTIVE
    member.updated_at = datetime.now(UTC).replace(tzinfo=None)
    record(db, user_id, actor_id, "studio.invited", "studio", user_id)


async def stop_studio(
    db: AsyncSession, user_id: UUID, status: StudioStatus, actor_id: UUID
) -> bool:
    """Suspend or end the studio this user's invitation created. True if changed."""
    studio = await locked_studio(db, user_id)
    if studio is None or studio.status is status:
        return False
    studio.status = status
    record(db, studio.id, actor_id, f"studio.{status.value}", "studio", studio.id)
    return True


async def name_studio(db: AsyncSession, user_id: UUID, name: str, country: str) -> None:
    """Fill a studio's empty name and country when its first owner onboards."""
    studio = await locked_studio(db, user_id)
    if studio is not None:
        studio.name = studio.name or name
        studio.country = studio.country or country
