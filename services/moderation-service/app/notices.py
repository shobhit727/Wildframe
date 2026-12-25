"""Copyright notices and official orders: the rules.

Every change locks its row first, so repeated or parallel requests apply once.
A title is hidden or restored before the change is committed; if that call
fails, nothing is recorded and the request is made again.
"""

import logging
from collections.abc import Callable
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from uuid import UUID

from prometheus_client import Gauge
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clients import send_message, set_hold
from app.core.enforcement import EnforcementError, HttpEnforcer
from app.core.settings import settings
from app.models import CreatorStrike, StrikeReason
from app.models.dmca import (
    HIDING,
    DMCATakedown,
    NoticeEvent,
    NoticeMessage,
    NoticeStatus,
    OfficialOrder,
)
from app.repositories import ContentFlagRepository, CreatorStrikeRepository
from app.schemas.dmca import CounterNoticeCreate, OrderCreate, TakedownCreate

logger = logging.getLogger(__name__)

ORDERS_OVERDUE = Gauge(
    "moderation_official_orders_overdue", "Open official orders past their deadline"
)
ORDERS_DUE_SOON = Gauge(
    "moderation_official_orders_due_within_hour", "Open official orders due in the next hour"
)
RESTORES_OVERDUE = Gauge(
    "moderation_counter_notice_restores_overdue",
    "Titles due back after a counter-notice for over an hour and still hidden",
)
MESSAGES_STUCK = Gauge("moderation_notice_messages_stuck", "Notice messages failed 5 times or more")


class NotFoundError(Exception):
    pass


class ConflictError(Exception):
    pass


def add_business_days(start: datetime, days: int) -> datetime:
    """``days`` Mondays-to-Fridays after ``start``. Public holidays are not known."""
    current = start
    while days > 0:
        current += timedelta(days=1)
        if current.weekday() < 5:
            days -= 1
    return current


def waiting_days(country: str | None) -> int:
    waits = settings.COUNTER_NOTICE_WAIT_BUSINESS_DAYS
    return waits.get(country or "", waits["default"])


def _audit(
    db: AsyncSession,
    subject_id: UUID,
    action: str,
    actor_id: UUID | None,
    detail: str | None = None,
) -> None:
    db.add(NoticeEvent(subject_id=subject_id, action=action, actor_id=actor_id, detail=detail))


def _mail(db: AsyncSession, address: str, title: str, message: str) -> None:
    db.add(NoticeMessage(email_address=address, title=title, message=message))


def _tell_creator(db: AsyncSession, notice: DMCATakedown, title: str, message: str) -> None:
    if notice.creator_id is not None:
        db.add(NoticeMessage(user_id=notice.creator_id, title=title, message=message))


async def _locked(db: AsyncSession, notice_id: UUID) -> DMCATakedown:
    notice = (
        await db.execute(select(DMCATakedown).where(DMCATakedown.id == notice_id).with_for_update())
    ).scalar_one_or_none()
    if notice is None:
        raise NotFoundError("Notice not found")
    return notice


async def _lock_key(db: AsyncSession, value: str) -> None:
    await db.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(value, 0))))


# -- intake -------------------------------------------------------------------


async def file_notice(
    db: AsyncSession, body: TakedownCreate, creator_id: UUID | None
) -> DMCATakedown:
    """Record a notice and queue the confirmation.

    Only an identical resend of a pending notice is the same notice. The sender's
    address is unproven, so anything else is recorded: a forged notice must not
    swallow or block a real one. What is capped is e-mail to one address.
    """
    email = body.reporter_email.lower()
    await _lock_key(db, f"notice:{email}")
    fields = body.model_dump(exclude={"good_faith", "accurate_and_authorised"})
    existing = (
        await db.execute(
            select(DMCATakedown)
            .where(
                DMCATakedown.status == NoticeStatus.PENDING.value,
                *(getattr(DMCATakedown, name) == value for name, value in fields.items()),
            )
            .limit(1)
        )
    ).scalar_one_or_none()
    if existing is not None:
        await db.commit()
        return existing
    recent = await db.scalar(
        select(func.count())
        .select_from(DMCATakedown)
        .where(
            func.lower(DMCATakedown.reporter_email) == email,
            DMCATakedown.created_at > datetime.now(UTC) - timedelta(days=1),
        )
    )
    notice = DMCATakedown(**fields, creator_id=creator_id)
    db.add(notice)
    await db.flush()
    _audit(db, notice.id, "filed", None)
    if (recent or 0) < settings.NOTICES_PER_EMAIL_PER_DAY:
        # Nothing the sender typed goes into this message.
        _mail(
            db,
            body.reporter_email,
            f"Copyright notice received: {notice.receipt}",
            f"We received a copyright notice about title {notice.content_id}. "
            f"Your receipt number is {notice.receipt}. Our staff will review it and tell "
            "you the outcome. If you did not send this, you can ignore this message.",
        )
    await db.commit()
    return notice


# -- staff decision -----------------------------------------------------------


async def decide(
    db: AsyncSession,
    notice_id: UUID,
    *,
    accept: bool,
    reason: str,
    admin_id: UUID,
    enforcer: HttpEnforcer,
) -> DMCATakedown:
    notice = await _locked(db, notice_id)
    wanted = NoticeStatus.ACCEPTED if accept else NoticeStatus.REJECTED
    if notice.status != NoticeStatus.PENDING.value:
        # Accepted notices move on; the decision itself stays "accept".
        accepted = notice.status != NoticeStatus.REJECTED.value
        if accepted == accept:
            await db.commit()
            return notice
        await db.rollback()
        raise ConflictError("This notice was already decided the other way")
    notice.status = wanted.value
    notice.decided_by = admin_id
    notice.decided_at = datetime.now(UTC)
    notice.decision_reason = reason
    _audit(db, notice.id, wanted.value, admin_id, reason)
    if not accept:
        # An accept that stopped half way may have left the title hidden.
        try:
            await set_hold(notice.content_id, notice.id, False)
        except EnforcementError:
            await db.rollback()
            raise
        _mail(
            db,
            notice.reporter_email,
            f"Copyright notice {notice.receipt}: not accepted",
            f"We did not remove the title. Reason: {reason}",
        )
        await db.commit()
        return notice

    # Database work first, then the calls that reach other services.
    strikes = await _strike(db, notice)
    try:
        await set_hold(notice.content_id, notice.id, True)
        if strikes >= settings.STRIKES_BEFORE_SUSPENSION:
            await _suspend(db, notice, strikes, enforcer)
    except EnforcementError:
        # Nothing is recorded, so the title must not stay hidden either. Release
        # while the notice is still locked, so a parallel accept cannot slip in.
        with suppress(EnforcementError):
            await set_hold(notice.content_id, notice.id, False)
        await db.rollback()
        raise
    _mail(
        db,
        notice.reporter_email,
        f"Copyright notice {notice.receipt}: accepted",
        "The title is no longer shown to users.",
    )
    # The link comes first: in-app messages are cut off at 1000 characters.
    _tell_creator(
        db,
        notice,
        "A title of yours was removed after a copyright notice",
        f"Appeal (counter-notice): {settings.WEB_BASE_URL}/notices/counter/{notice.id}\n"
        f"Title {notice.content_id} is hidden under notice {notice.receipt}. Nothing was "
        f"deleted. Reason: {reason}",
    )
    await db.commit()
    return notice


async def _strike(db: AsyncSession, notice: DMCATakedown) -> int:
    """A copyright strike on the existing ladder; returns the active strikes."""
    if notice.creator_id is None:
        logger.warning("notice %s: the title records no creator, no strike", notice.id)
        return 0
    strikes = CreatorStrikeRepository(db)
    await strikes.lock_creator(notice.creator_id)
    await strikes.create(
        CreatorStrike(
            creator_id=notice.creator_id,
            strike_reason=StrikeReason.COPYRIGHT,
            related_notice_id=notice.id,
            is_active=True,
            expires_at=datetime.now(UTC) + timedelta(days=settings.STRIKE_EXPIRES_DAYS),
        )
    )
    active = await strikes.count_active_for_update(notice.creator_id)
    notice.repeat_infringer_count = active
    return active


async def _suspend(
    db: AsyncSession, notice: DMCATakedown, active: int, enforcer: HttpEnforcer
) -> None:
    assert notice.creator_id is not None
    applied = await enforcer.suspend_creator(
        notice.creator_id, f"copyright strikes, notice {notice.id}"
    )
    if applied:
        _audit(db, notice.id, "creator_suspended", notice.decided_by, f"{active} strikes")
    if active == settings.STRIKES_BEFORE_SUSPENSION:
        await ContentFlagRepository(db).enqueue_event(
            topic="creator.suspended",
            event_key=f"{notice.creator_id}:suspended",
            payload={
                "creator_id": str(notice.creator_id),
                "active_strikes": active,
                "reason": f"auto-suspended after {active} strikes",
                "triggering_notice_id": str(notice.id),
            },
        )


# -- counter-notice, court case, restore ---------------------------------------


async def counter(
    db: AsyncSession, notice_id: UUID, body: CounterNoticeCreate, user_id: UUID
) -> DMCATakedown:
    notice = await _locked(db, notice_id)
    # Same answer for someone else's notice as for no notice at all.
    if notice.creator_id != user_id:
        await db.rollback()
        raise NotFoundError("Notice not found")
    if notice.status in (NoticeStatus.COUNTERED.value, NoticeStatus.COURT.value):
        await db.commit()
        return notice
    if notice.status != NoticeStatus.ACCEPTED.value:
        await db.rollback()
        raise ConflictError("This notice cannot be countered")
    now = datetime.now(UTC)
    notice.status = NoticeStatus.COUNTERED.value
    notice.counter_notice = body.counter_reason
    notice.counter_name = body.name
    notice.counter_address = body.address
    notice.counter_filed_at = now
    days = waiting_days(notice.country)
    notice.restore_due_at = add_business_days(now, days)
    _audit(db, notice.id, "countered", user_id, f"signed {body.signature}")
    _mail(
        db,
        notice.reporter_email,
        f"Copyright notice {notice.receipt}: counter-notice received",
        "The creator of the title says it was removed by mistake or misidentification, and "
        "consents to the jurisdiction of the competent court.\n\n"
        # E-mail drops anything shaped like a tag, so keep their brackets visible.
        f"Name: {body.name}\nAddress: {body.address}\nStatement: {body.counter_reason}\n\n".translate(
            str.maketrans("<>", "()")
        )
        + f"The title will be shown again after {days} business days unless you tell us that "
        "you have started a court case.",
    )
    await db.commit()
    return notice


async def court_case(
    db: AsyncSession, notice_id: UUID, reference: str, admin_id: UUID
) -> DMCATakedown:
    """Staff record that a court case was started: the title stays hidden."""
    notice = await _locked(db, notice_id)
    if notice.status == NoticeStatus.COURT.value:
        await db.commit()
        return notice
    if notice.status != NoticeStatus.COUNTERED.value:
        await db.rollback()
        raise ConflictError("Only a countered notice can be held for a court case")
    notice.status = NoticeStatus.COURT.value
    notice.court_reference = reference
    notice.restore_due_at = None
    _audit(db, notice.id, "court_case", admin_id, reference)
    await db.commit()
    return notice


async def restore(
    db: AsyncSession, notice_id: UUID, *, actor_id: UUID | None, reason: str
) -> DMCATakedown:
    """Undo a takedown: release the hold and withdraw its strike."""
    notice = await _locked(db, notice_id)
    if notice.status == NoticeStatus.RESTORED.value:
        await db.commit()
        return notice
    if notice.status not in HIDING:
        await db.rollback()
        raise ConflictError("This notice is not hiding a title")
    try:
        await set_hold(notice.content_id, notice.id, False)
    except EnforcementError:
        await db.rollback()
        raise
    await _restore_recorded(db, notice, actor_id, reason)
    await db.commit()
    return notice


async def _restore_recorded(
    db: AsyncSession, notice: DMCATakedown, actor_id: UUID | None, reason: str
) -> None:
    notice.status = NoticeStatus.RESTORED.value
    notice.restored_at = datetime.now(UTC)
    for strike in (
        await db.execute(select(CreatorStrike).where(CreatorStrike.related_notice_id == notice.id))
    ).scalars():
        strike.is_active = False
    _audit(db, notice.id, "restored", actor_id, reason)
    text = f"The takedown under notice {notice.receipt} has ended."
    _mail(db, notice.reporter_email, f"Copyright notice {notice.receipt}: title restored", text)
    _tell_creator(db, notice, "A takedown of your title has ended", text)


# -- official orders ----------------------------------------------------------


async def create_order(db: AsyncSession, body: OrderCreate, admin_id: UUID) -> OfficialOrder:
    order = OfficialOrder(**body.model_dump())
    db.add(order)
    await db.flush()
    _audit(db, order.id, "order_received", admin_id, order.reference)
    await db.commit()
    return order


async def _locked_order(db: AsyncSession, order_id: UUID) -> OfficialOrder:
    order = (
        await db.execute(
            select(OfficialOrder).where(OfficialOrder.id == order_id).with_for_update()
        )
    ).scalar_one_or_none()
    if order is None:
        raise NotFoundError("Order not found")
    return order


async def complete_order(
    db: AsyncSession, order_id: UUID, *, outcome: str, hide_title: bool, admin_id: UUID
) -> OfficialOrder:
    order = await _locked_order(db, order_id)
    if order.status == "done":
        if hide_title and not order.title_hidden:
            await db.rollback()
            raise ConflictError("This order was completed without hiding the title")
        await db.commit()
        return order
    if hide_title:
        if order.content_id is None:
            await db.rollback()
            raise ConflictError("This order names no title")
        try:
            await set_hold(order.content_id, order.id, True)
        except EnforcementError:
            await db.rollback()
            raise
    order.status = "done"
    order.outcome = outcome
    order.title_hidden = hide_title
    order.completed_by = admin_id
    order.completed_at = datetime.now(UTC)
    _audit(db, order.id, "order_completed", admin_id, outcome)
    await db.commit()
    return order


async def restore_order(
    db: AsyncSession, order_id: UUID, *, reason: str, admin_id: UUID
) -> OfficialOrder:
    order = await _locked_order(db, order_id)
    if not order.title_hidden or order.content_id is None:
        await db.rollback()
        raise ConflictError("This order is not hiding a title")
    try:
        await set_hold(order.content_id, order.id, False)
    except EnforcementError:
        await db.rollback()
        raise
    order.title_hidden = False
    _audit(db, order.id, "order_restored", admin_id, reason)
    await db.commit()
    return order


# -- the job ------------------------------------------------------------------


async def restore_due(db: AsyncSession) -> int:
    """Restore every title whose waiting period has passed.

    The due time is in the database, so a restart loses nothing; each row is
    locked and skipped by other workers, so it is restored once.
    """
    done = 0
    failed: list[UUID] = []
    while True:
        notice = (
            await db.execute(
                select(DMCATakedown)
                .where(
                    DMCATakedown.status == NoticeStatus.COUNTERED.value,
                    DMCATakedown.restore_due_at <= datetime.now(UTC),
                    DMCATakedown.id.not_in(failed),
                )
                .order_by(DMCATakedown.restore_due_at)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
        ).scalar_one_or_none()
        if notice is None:
            await db.rollback()
            return done
        try:
            await set_hold(notice.content_id, notice.id, False)
        except EnforcementError:
            failed.append(notice.id)
            await db.rollback()
            continue
        await _restore_recorded(db, notice, None, "waiting period after counter-notice ended")
        await db.commit()
        done += 1


async def send_pending(db: AsyncSession, limit: int = 50) -> int:
    """Send queued messages. A failed one waits longer each time, up to an hour."""
    sent = 0
    for _ in range(limit):
        row = (
            await db.execute(
                select(NoticeMessage)
                .where(
                    NoticeMessage.sent_at.is_(None),
                    NoticeMessage.next_attempt_at <= datetime.now(UTC),
                )
                .order_by(NoticeMessage.created_at)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
        ).scalar_one_or_none()
        if row is None:
            break
        body: dict = {"title": row.title[:200], "message": row.message, "event_id": str(row.id)}
        if row.email_address is not None:
            body |= {"channel": "email", "email_address": row.email_address}
        else:
            body |= {"channel": "in-app", "user_id": str(row.user_id)}
        if await send_message(body):
            row.sent_at = datetime.now(UTC)
            sent += 1
        else:
            row.attempts += 1
            row.next_attempt_at = datetime.now(UTC) + timedelta(
                seconds=min(60 * 2 ** min(row.attempts, 6), 3600)
            )
        await db.commit()
    await db.rollback()
    return sent


async def update_gauges(db: AsyncSession) -> None:
    now = datetime.now(UTC)
    open_orders = OfficialOrder.status == "open"
    overdue = await db.scalar(
        select(func.count())
        .select_from(OfficialOrder)
        .where(open_orders, OfficialOrder.deadline_at < now)
    )
    ORDERS_OVERDUE.set(overdue or 0)
    soon = await db.scalar(
        select(func.count())
        .select_from(OfficialOrder)
        .where(open_orders, OfficialOrder.deadline_at.between(now, now + timedelta(hours=1)))
    )
    ORDERS_DUE_SOON.set(soon or 0)
    late = await db.scalar(
        select(func.count())
        .select_from(DMCATakedown)
        .where(
            DMCATakedown.status == NoticeStatus.COUNTERED.value,
            DMCATakedown.restore_due_at < now - timedelta(hours=1),
        )
    )
    RESTORES_OVERDUE.set(late or 0)
    stuck = await db.scalar(
        select(func.count())
        .select_from(NoticeMessage)
        .where(NoticeMessage.sent_at.is_(None), NoticeMessage.attempts >= 5)
    )
    MESSAGES_STUCK.set(stuck or 0)
    await db.rollback()


async def run_once(sessions: Callable[[], AsyncSession]) -> None:
    """One pass. Each step has its own session, so one failing spares the others."""
    for step in (restore_due, send_pending, update_gauges):
        try:
            async with sessions() as db:
                await step(db)
        except Exception:  # noqa: BLE001 - the job must survive
            logger.exception("notice job step failed: %s", step.__name__)
