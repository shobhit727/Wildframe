"""Studio members, invitations, settings, log, and the access check."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from wildframe_observability.client_ip import client_ip

from app import studio_access, studio_members
from app.api.studio_auth import StepUp, require_studio_step_up, studio_user, verified_email
from app.core.database import get_db
from app.core.settings import settings
from app.models import (
    MemberStatus,
    Studio,
    StudioAuditEvent,
    StudioMember,
    StudioRole,
)
from app.schemas.studio import (
    AuditEvent,
    InvitationAccept,
    InvitationCreate,
    InvitationCreated,
    Member,
    MemberChange,
    MyStudio,
    StudioAccess,
    StudioSettings,
)

#: How long a caller of the access check may keep an answer.
ACCESS_CACHE_SECONDS = 30

router = APIRouter(prefix="/api/v1/studio", tags=["studio"])
internal_router = APIRouter(prefix="/internal", tags=["internal"])

User = Annotated[UUID, Depends(studio_user)]
Db = Annotated[AsyncSession, Depends(get_db)]
Step = Annotated[StepUp, Depends(require_studio_step_up)]


def _ip(request: Request) -> str:
    return client_ip(request, settings.TRUSTED_PROXIES)


async def _allow(
    db: AsyncSession, request: Request, user_id: UUID, studio_id: UUID, action: str
) -> None:
    """404 to anyone outside the studio; 403, logged, to a member without the right."""
    member = await db.get(StudioMember, (studio_id, user_id), populate_existing=True)
    if member is None or member.status is not MemberStatus.ACTIVE:
        raise HTTPException(status_code=404, detail="studio not found")
    if await studio_access.decide(db, user_id, studio_id, action) is None:
        studio_access.record(
            db, studio_id, user_id, action, outcome="refused", source_ip=_ip(request)
        )
        await db.commit()
        raise HTTPException(status_code=403, detail="not allowed")


async def _run(operation):
    try:
        return await operation
    except studio_members.StudioError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


def _member(member: StudioMember, content_ids: list[UUID]) -> Member:
    return Member(
        user_id=member.user_id,
        role=member.role,
        all_titles=member.all_titles,
        content_ids=content_ids,
    )


@router.get("/me", response_model=list[MyStudio])
async def my_studios(user_id: User, db: Db):
    """The studios the caller belongs to."""
    stmt = (
        select(Studio, StudioMember)
        .join(StudioMember, StudioMember.studio_id == Studio.id)
        .where(StudioMember.user_id == user_id, StudioMember.status == MemberStatus.ACTIVE)
        .order_by(Studio.created_at)
    )
    return [
        MyStudio(
            studio_id=studio.id,
            name=studio.name,
            status=studio.status,
            role=member.role,
            all_titles=member.all_titles,
            two_person_approval=studio.two_person_approval,
        )
        for studio, member in (await db.execute(stmt)).all()
    ]


@router.post("/invitations/accept", response_model=Member)
async def accept_invitation(
    payload: InvitationAccept,
    request: Request,
    user_id: User,
    email: Annotated[str, Depends(verified_email)],
    db: Db,
):
    member = await _run(studio_members.accept(db, payload.token, user_id, email, _ip(request)))
    return _member(member, [])


@router.get("/{studio_id}/members", response_model=list[Member])
async def list_members(studio_id: UUID, request: Request, user_id: User, db: Db):
    await _allow(db, request, user_id, studio_id, "manage_members")
    stmt = (
        select(StudioMember)
        .where(StudioMember.studio_id == studio_id, StudioMember.status == MemberStatus.ACTIVE)
        .order_by(StudioMember.created_at)
    )
    titles = await studio_members.grants(db, studio_id)
    return [_member(m, titles.get(m.user_id, [])) for m in (await db.execute(stmt)).scalars()]


@router.patch("/{studio_id}/members/{member_id}", response_model=Member)
async def change_member(
    studio_id: UUID,
    member_id: UUID,
    payload: MemberChange,
    request: Request,
    user_id: User,
    step_up: Step,
    db: Db,
):
    await _allow(db, request, user_id, studio_id, "manage_members")
    await step_up.require()
    member = await _run(
        studio_members.change(
            db,
            studio_id,
            user_id,
            member_id,
            payload.role,
            payload.all_titles,
            payload.content_ids,
            _ip(request),
        )
    )
    titles = await studio_members.grants(db, studio_id)
    return _member(member, titles.get(member_id, []))


@router.delete("/{studio_id}/members/{member_id}", status_code=204)
async def remove_member(
    studio_id: UUID, member_id: UUID, request: Request, user_id: User, step_up: Step, db: Db
):
    await _allow(db, request, user_id, studio_id, "manage_members")
    await step_up.require()
    await _run(studio_members.remove(db, studio_id, user_id, member_id, _ip(request)))


@router.post("/{studio_id}/invitations", response_model=InvitationCreated)
async def create_invitation(
    studio_id: UUID,
    payload: InvitationCreate,
    request: Request,
    response: Response,
    user_id: User,
    step_up: Step,
    db: Db,
):
    """The token is in this answer only; the owner passes it to the invited person."""
    await _allow(db, request, user_id, studio_id, "manage_members")
    if payload.role is StudioRole.OWNER:
        await step_up.require()
    invitation, token = await _run(
        studio_members.invite(
            db,
            studio_id,
            user_id,
            payload.email,
            payload.role,
            payload.all_titles,
            _ip(request),
        )
    )
    response.headers["Cache-Control"] = "no-store"
    return InvitationCreated(id=invitation.id, token=token, expires_at=invitation.expires_at)


@router.patch("/{studio_id}/settings", response_model=StudioSettings)
async def change_settings(
    studio_id: UUID,
    payload: StudioSettings,
    request: Request,
    user_id: User,
    step_up: Step,
    db: Db,
):
    """Turning the second approval off needs step-up; turning it on does not."""
    await _allow(db, request, user_id, studio_id, "manage_members")
    if not payload.two_person_approval:
        await step_up.require()
    await _run(
        studio_members.set_two_person_approval(
            db, studio_id, user_id, payload.two_person_approval, _ip(request)
        )
    )
    return payload


@router.get("/{studio_id}/log", response_model=list[AuditEvent])
async def studio_log(
    studio_id: UUID,
    request: Request,
    user_id: User,
    db: Db,
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
):
    """Newest first."""
    await _allow(db, request, user_id, studio_id, "view_log")
    stmt = (
        select(StudioAuditEvent)
        .where(StudioAuditEvent.studio_id == studio_id)
        .order_by(StudioAuditEvent.created_at.desc(), StudioAuditEvent.id)
        .limit(limit)
        .offset(offset)
    )
    return list((await db.execute(stmt)).scalars())


@internal_router.get("/studio-access", response_model=StudioAccess)
async def studio_access_check(
    response: Response,
    user_id: User,
    db: Db,
    studio: UUID,
    action: str = Query(..., max_length=32),
    content: UUID | None = None,
    user: UUID | None = None,
):
    """May this caller do this? Another service forwards the caller's own token.

    It answers only about the token's subject. ``studio`` must be the studio
    stored on the title, never one the caller sent.
    """
    response.headers["Cache-Control"] = f"private, max-age={ACCESS_CACHE_SECONDS}"
    if user is not None and user != user_id:
        return StudioAccess(allowed=False)
    member = await studio_access.decide(db, user_id, studio, action, content)
    if member is None:
        return StudioAccess(allowed=False)
    return StudioAccess(allowed=True, role=member.role, all_titles=member.all_titles)
