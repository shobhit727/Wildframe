"""Copyright notices (form to decision) and official orders.

The sender of a notice needs no account. Their personal details are returned to
staff only. Staff actions that hide or restore a title, or stop a clock, need a
verified admin who has just re-entered their password.
"""

from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import UUID

import redis.asyncio as redis
from fastapi import APIRouter, Depends, Header, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import notices
from app.api.moderation_routes import _decode_token, get_current_admin_id, get_current_user_id
from app.core.content_client import (
    ContentNotFoundError,
    ContentServiceUnavailableError,
    resolve_content_owner,
)
from app.core.database import get_db
from app.core.enforcement import EnforcementError, HttpEnforcer
from app.core.settings import settings
from app.models.dmca import DMCATakedown, NoticeEvent, OfficialOrder
from app.schemas.dmca import (
    CounterNoticeCreate,
    NoticeDecision,
    OrderComplete,
    OrderCreate,
    Reason,
    TakedownCreate,
)

router = APIRouter(prefix="/api/v1/moderation", tags=["copyright"])

Database = Annotated[AsyncSession, Depends(get_db)]
Admin = Annotated[str, Depends(get_current_admin_id)]
User = Annotated[str, Depends(get_current_user_id)]


async def _consume_step_up(jti: str, exp: int | float | None) -> bool:
    """Mark a step-up token used; True when it already was.

    The key is the one the other services write, so a grant works once.
    """
    ttl = 300
    if isinstance(exp, (int, float)):
        ttl = max(1, int(exp - datetime.now(UTC).timestamp()))
    client = redis.from_url(
        settings.REDIS_URL,
        socket_timeout=settings.REDIS_SOCKET_TIMEOUT,
        socket_connect_timeout=settings.REDIS_SOCKET_CONNECT_TIMEOUT,
    )
    try:
        return not await client.set(f"stepup:jti:{jti}", "1", nx=True, ex=ttl)
    finally:
        await client.aclose()


async def step_up_admin(
    admin_id: Admin,
    x_admin_reauth: Annotated[str | None, Header(alias="X-Admin-Reauth")] = None,
) -> str:
    refused = HTTPException(status_code=403, detail="Step-up authentication required")
    if not x_admin_reauth:
        raise refused
    try:
        grant = await _decode_token(x_admin_reauth, expected_type="admin_step_up")
    except HTTPException as exc:
        if exc.status_code == 401:
            raise refused from exc
        raise
    jti = grant.get("jti")
    if (
        str(grant.get("sub")) != admin_id
        or grant.get("role") != "admin"
        or grant.get("arv") != settings.ADMIN_ROLE_VERSION
        or grant.get("scope") != "admin:destructive"
        or "pwd" not in (grant.get("amr") or [])
        or not isinstance(jti, str)
    ):
        raise refused
    try:
        used = await _consume_step_up(jti, grant.get("exp"))
    except Exception as exc:  # no replay protection, no grant
        raise HTTPException(status_code=503, detail="Step-up is unavailable") from exc
    if used:
        raise refused
    return admin_id


StepUpAdmin = Annotated[str, Depends(step_up_admin)]


async def _run(call):
    """Map the rules' refusals to HTTP answers."""
    try:
        return await call
    except notices.NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except notices.ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except EnforcementError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


def _row(row) -> dict:
    return {column.key: getattr(row, column.key) for column in row.__table__.columns}


def _for_creator(notice: DMCATakedown) -> dict:
    """What the creator of the title may see: never who sent the notice."""
    return {
        "id": notice.id,
        "receipt": notice.receipt,
        "content_id": notice.content_id,
        "status": notice.status,
        "reason": notice.decision_reason,
        "decided_at": notice.decided_at,
        "waiting_business_days": notices.waiting_days(notice.country),
        "restore_due_at": notice.restore_due_at,
    }


# -- anyone -------------------------------------------------------------------


@router.post("/notices", status_code=201)
async def file_notice(body: TakedownCreate, db: Database) -> dict:
    try:
        creator_id = await resolve_content_owner(body.content_id)
    except ContentNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Title not found") from exc
    except ContentServiceUnavailableError as exc:
        raise HTTPException(status_code=503, detail="Try again in a few minutes") from exc
    notice = await notices.file_notice(db, body, creator_id)
    return {"receipt": notice.receipt, "received_at": notice.created_at}


@router.get("/notices/receipt/{receipt}")
async def notice_status(receipt: str, db: Database) -> dict:
    """State of a notice for whoever holds its receipt number. No names."""
    notice = (
        await db.execute(select(DMCATakedown).where(DMCATakedown.receipt == receipt[:20].upper()))
    ).scalar_one_or_none()
    if notice is None:
        raise HTTPException(status_code=404, detail="Notice not found")
    return {
        "receipt": notice.receipt,
        "status": notice.status,
        "received_at": notice.created_at,
        "decided_at": notice.decided_at,
    }


# -- the creator of the title ----------------------------------------------------


@router.get("/notices/mine")
async def notices_against_me(user_id: User, db: Database) -> dict:
    rows = await db.execute(
        select(DMCATakedown)
        .where(
            DMCATakedown.creator_id == UUID(user_id),
            DMCATakedown.status.not_in(["pending", "rejected"]),
        )
        .order_by(DMCATakedown.created_at.desc())
        .limit(200)
    )
    return {"items": [_for_creator(n) for n in rows.scalars()]}


@router.post("/notices/{notice_id}/counter")
async def counter_notice(
    notice_id: UUID, body: CounterNoticeCreate, user_id: User, db: Database
) -> dict:
    return _for_creator(await _run(notices.counter(db, notice_id, body, UUID(user_id))))


# -- staff ----------------------------------------------------------------------


@router.get("/notices")
async def list_notices(
    admin_id: Admin,
    db: Database,
    status: Literal["pending", "accepted", "rejected", "countered", "court", "restored"] = (
        "pending"
    ),
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> dict:
    rows = await db.execute(
        select(DMCATakedown)
        .where(DMCATakedown.status == status)
        .order_by(DMCATakedown.created_at, DMCATakedown.id)
        .limit(limit)
    )
    return {"items": [_row(n) for n in rows.scalars()]}


@router.get("/notices/{notice_id}")
async def get_notice(notice_id: UUID, admin_id: Admin, db: Database) -> dict:
    notice = await db.get(DMCATakedown, notice_id)
    if notice is None:
        raise HTTPException(status_code=404, detail="Notice not found")
    events = await db.execute(
        select(NoticeEvent)
        .where(NoticeEvent.subject_id == notice_id)
        .order_by(NoticeEvent.created_at, NoticeEvent.id)
    )
    return _row(notice) | {"audit": [_row(e) for e in events.scalars()]}


@router.post("/notices/{notice_id}/decision")
async def decide(
    notice_id: UUID,
    body: NoticeDecision,
    admin_id: StepUpAdmin,
    db: Database,
    authorization: Annotated[str, Header(alias="Authorization")] = "",
) -> dict:
    notice = await _run(
        notices.decide(
            db,
            notice_id,
            accept=body.decision == "accept",
            reason=body.reason,
            admin_id=UUID(admin_id),
            enforcer=HttpEnforcer(authorization),
        )
    )
    return _row(notice)


@router.post("/notices/{notice_id}/court-case")
async def court_case(notice_id: UUID, body: Reason, admin_id: StepUpAdmin, db: Database) -> dict:
    return _row(await _run(notices.court_case(db, notice_id, body.reason, UUID(admin_id))))


@router.post("/notices/{notice_id}/restore")
async def restore(notice_id: UUID, body: Reason, admin_id: StepUpAdmin, db: Database) -> dict:
    return _row(
        await _run(notices.restore(db, notice_id, actor_id=UUID(admin_id), reason=body.reason))
    )


@router.post("/orders", status_code=201)
async def create_order(body: OrderCreate, admin_id: Admin, db: Database) -> dict:
    return _row(await notices.create_order(db, body, UUID(admin_id)))


@router.get("/orders")
async def list_orders(
    admin_id: Admin,
    db: Database,
    status: Literal["open", "done"] = "open",
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
) -> dict:
    rows = await db.execute(
        select(OfficialOrder)
        .where(OfficialOrder.status == status)
        .order_by(OfficialOrder.deadline_at, OfficialOrder.id)
        .limit(limit)
    )
    now = datetime.now(UTC)
    return {
        "items": [
            _row(o) | {"overdue": status == "open" and _aware(o.deadline_at) < now}
            for o in rows.scalars()
        ]
    }


@router.post("/orders/{order_id}/complete")
async def complete_order(
    order_id: UUID, body: OrderComplete, admin_id: StepUpAdmin, db: Database
) -> dict:
    return _row(
        await _run(
            notices.complete_order(
                db,
                order_id,
                outcome=body.outcome,
                hide_title=body.hide_title,
                admin_id=UUID(admin_id),
            )
        )
    )


@router.post("/orders/{order_id}/restore")
async def restore_order(order_id: UUID, body: Reason, admin_id: StepUpAdmin, db: Database) -> dict:
    return _row(
        await _run(notices.restore_order(db, order_id, reason=body.reason, admin_id=UUID(admin_id)))
    )


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)
