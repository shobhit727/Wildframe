"""The account deletion coordinator, and auth-service's own part of it.

The request row is the outbox: a step is committed first and published from the
committed state, so a crash anywhere repeats a step and never skips one. Every
step is safe to repeat. See docs/adr and docs/runbooks/account-deletion.md.
"""

import asyncio
import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import httpx
from prometheus_client import Gauge
from sqlalchemy import delete, or_, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession
from wildframe_auth import revoke_entry, session_entry
from wildframe_compliance.erasure import (
    DELETION_TOPIC,
    ERASED_TOPIC,
    EXPORT_PATH,
    INTERNAL_SUBSCRIPTION_PATH,
    Anonymise,
    Delete,
    Expire,
    PrivacyMap,
    consume,
    erase,
    event_payload,
    every,
    export,
    publish_json,
    purge,
)

from app.core.settings import settings
from app.models import (
    AgeVerification,
    AuthSession,
    ConsentRecord,
    DataExport,
    ErasureRequest,
    LoginAudit,
    RefreshToken,
    SecurityAudit,
    TokenBlacklist,
    User,
    UserModerationState,
)
from app.models.privacy import ConsentRecordArchive
from app.repositories import AuthSessionRepository
from app.security import TokenManager

logger = logging.getLogger(__name__)

SERVICE = "auth-service"
OVERDUE = Gauge(
    "wildframe_erasure_overdue_requests",
    "Account deletions not started or not completed after the deadline",
)
BILLING_FAILING = Gauge(
    "wildframe_erasure_billing_failing",
    "Account deletions whose subscription has not been stopped for too long",
)
# Where each service listens. Written out so the network-policy test sees each call.
SERVICE_URLS = {
    "user-service": "http://user-service:8000",
}
# Services accept only their own names in production, or localhost.
_INTERNAL_HOST = "localhost"

_CONSENT_PROOF = "proof of what was consented to; the id no longer leads to a person"
_NO_NETWORK_ID = {"ip_address": None, "user_agent": None}
# Also the free text, which may name the person.
_CONSENT_CLEARED = {**_NO_NETWORK_ID, "withdrawal_reason": None, "consent_metadata": None}

PRIVACY = PrivacyMap(
    service=SERVICE,
    rules=(
        Delete(User, column="id"),
        Delete(RefreshToken),
        Delete(TokenBlacklist),
        Delete(AgeVerification),
        Delete(UserModerationState),
        Anonymise(
            AuthSession,
            {"device": None, "amr": None, "auth_time": None},
            reason="an ended session is kept until no token of it can still be valid",
        ),
        Anonymise(
            LoginAudit,
            {"email": None, "user_agent": None},
            reason="security log, IP address kept; removed after LOGIN_AUDIT_RETENTION_DAYS",
        ),
        Anonymise(
            SecurityAudit,
            {"details": None},
            reason="security log; removed after SECURITY_AUDIT_RETENTION_DAYS",
        ),
        Anonymise(ConsentRecord, _CONSENT_CLEARED, reason=_CONSENT_PROOF),
        Anonymise(ConsentRecordArchive, _CONSENT_CLEARED, reason=_CONSENT_PROOF),
    ),
    expiries=(
        Expire(LoginAudit, "created_at", "LOGIN_AUDIT_RETENTION_DAYS", 365),
        Expire(SecurityAudit, "created_at", "SECURITY_AUDIT_RETENTION_DAYS", 365),
        Expire(RefreshToken, "expires_at", "EXPIRED_TOKEN_RETENTION_DAYS", 30),
        Expire(TokenBlacklist, "expires_at", "EXPIRED_TOKEN_RETENTION_DAYS", 30),
        # Far longer than a refresh token lives.
        Expire(AuthSession, "last_seen_at", "EXPIRED_TOKEN_RETENTION_DAYS", 30),
        # Must outlive every backup, or a restore could bring an account back.
        Expire(ErasureRequest, "completed_at", "ERASURE_LEDGER_RETENTION_DAYS", 400),
    ),
)


def utcnow() -> datetime:
    return datetime.now(UTC)


async def schedule(
    db: AsyncSession, user_id: uuid.UUID, now: datetime | None = None
) -> ErasureRequest:
    """Start the grace period, or return the request already under way."""
    now = now or utcnow()
    row = (
        await db.execute(
            select(ErasureRequest).where(ErasureRequest.user_id == user_id).with_for_update()
        )
    ).scalar_one_or_none()
    if row is not None and row.status != "cancelled":
        return row
    if row is None:
        row = ErasureRequest(user_id=user_id, answers={}, attempts=0)
        db.add(row)
    row.billing_next_at = row.billing_failing_since = row.billing_ended_at = None
    row.status = "scheduled"
    row.requested_at = now
    row.execute_after = now + timedelta(days=settings.ERASURE_GRACE_DAYS)
    await db.flush()
    return row


async def cancel(db: AsyncSession, user_id: uuid.UUID, now: datetime | None = None) -> bool:
    """Undo a request while its grace period lasts."""
    result = await db.execute(
        update(ErasureRequest)
        .where(
            ErasureRequest.user_id == user_id,
            ErasureRequest.status == "scheduled",
            ErasureRequest.execute_after > (now or utcnow()),
        )
        .values(status="cancelled")
    )
    return bool(cast(CursorResult[Any], result).rowcount > 0)


async def _end_sessions(db: AsyncSession, user_id: uuid.UUID) -> None:
    """End access everywhere: services that verify tokens themselves read the list."""
    sessions = AuthSessionRepository(db)
    await sessions.end_all_for_user(user_id)
    lifetime = timedelta(minutes=settings.JWT_EXPIRATION_MINUTES)
    listed_until = (utcnow() + lifetime).timestamp()
    ids = await db.execute(select(AuthSession.sid).where(AuthSession.user_id == user_id))
    for sid in ids.scalars().all():
        await revoke_entry(session_entry(sid), listed_until)


async def _erase_own_data(db, request: ErasureRequest, now: datetime) -> None:
    await _end_sessions(db, request.user_id)
    email = (
        await db.execute(select(User.email).where(User.id == request.user_id))
    ).scalar_one_or_none()
    if email:
        # Failed sign-ins are logged by address only.
        await db.execute(
            update(LoginAudit).where(LoginAudit.email == email).values(email=None, user_agent=None)
        )
    summary = await erase(db, PRIVACY, request.user_id)
    # Not in the map: an export must not contain the previous export.
    await db.execute(delete(DataExport).where(DataExport.user_id == request.user_id))
    request.answers = {SERVICE: {"at": now.isoformat(), "summary": summary}}


def _finish_if_answered(request: ErasureRequest, now: datetime) -> None:
    if request.billing_ended_at is None:
        return
    if set(settings.ERASURE_SERVICES) <= set(request.answers):
        request.status = "completed"
        request.completed_at = now


async def call_billing(action: str, user_id: uuid.UUID) -> None:
    """``cancel-renewal`` or ``end``. Raises unless billing did it."""
    url = f"{settings.BILLING_SERVICE_URL}{INTERNAL_SUBSCRIPTION_PATH}/{user_id}/{action}"
    headers = {
        "Authorization": f"Bearer {TokenManager.create_internal_token(user_id)}",
        "Host": _INTERNAL_HOST,
    }
    async with httpx.AsyncClient(timeout=15) as client:
        (await client.post(url, headers=headers)).raise_for_status()


async def sync_billing(
    db: AsyncSession, request_id: uuid.UUID, now: datetime, billing=None
) -> None:
    """Bring the subscription in line with one request, and record how it went.

    Waiting out the grace period, renewal is stopped (again every hour, so a
    checkout finished meanwhile does not renew); once deletion runs, the
    subscription ends. A failure is retried for as long as it takes.
    """
    request = await db.get(ErasureRequest, request_id, populate_existing=True)
    if request is None or request.status not in ("scheduled", "running"):
        return
    user_id, state = request.user_id, request.status
    await db.commit()  # nothing stays locked while billing talks to Stripe
    action = "cancel-renewal" if state == "scheduled" else "end"
    try:
        await (billing or call_billing)(action, user_id)
        error = None
    except Exception as exc:  # noqa: BLE001 - kept and retried
        error = type(exc).__name__
    request = await db.get(ErasureRequest, request_id, with_for_update=True, populate_existing=True)
    if request is None or request.status != state:
        await db.commit()
        return
    if error:
        logger.error("erasure %s: billing %s failed (%s); will retry", request_id, action, error)
        request.billing_failing_since = request.billing_failing_since or now
        wait = settings.ERASURE_BILLING_RETRY_SECONDS
    else:
        request.billing_failing_since = None
        wait = settings.ERASURE_BILLING_RECHECK_SECONDS
        if action == "end":
            request.billing_ended_at = now
            _finish_if_answered(request, now)
    request.billing_next_at = now + timedelta(seconds=wait)
    await db.commit()


async def _sync_due_billing(session_factory, now: datetime, billing) -> None:
    async with session_factory() as db:
        due = (
            (
                await db.execute(
                    select(ErasureRequest.id).where(
                        ErasureRequest.status.in_(("scheduled", "running")),
                        ErasureRequest.billing_ended_at.is_(None),
                        or_(
                            ErasureRequest.billing_next_at.is_(None),
                            ErasureRequest.billing_next_at <= now,
                        ),
                    )
                )
            )
            .scalars()
            .all()
        )
    for request_id in due:
        async with session_factory() as db:
            await sync_billing(db, request_id, now, billing)


async def _start_due(session_factory, now: datetime) -> None:
    async with session_factory() as db:
        due = (
            (
                await db.execute(
                    select(ErasureRequest.id).where(
                        ErasureRequest.status == "scheduled", ErasureRequest.execute_after <= now
                    )
                )
            )
            .scalars()
            .all()
        )
    for request_id in due:
        try:
            async with session_factory() as db:
                request = (
                    await db.execute(
                        select(ErasureRequest)
                        .where(
                            ErasureRequest.id == request_id, ErasureRequest.status == "scheduled"
                        )
                        .with_for_update(skip_locked=True)
                    )
                ).scalar_one_or_none()
                if request is None:  # cancelled, or another replica has it
                    continue
                await _erase_own_data(db, request, now)
                request.status = "running"
                request.publish_after = now + timedelta(
                    minutes=settings.ERASURE_PROPAGATION_DELAY_MINUTES
                )
                request.last_published_at = None
                request.billing_next_at = None  # end the subscription now
                await db.commit()
        except Exception as exc:  # noqa: BLE001 - one account must not hold back the rest
            # The type only: a database error quotes the e-mail address.
            logger.error(
                "erasure %s could not start (%s); will retry", request_id, type(exc).__name__
            )


async def _publish_pending(session_factory, now: datetime, publish) -> None:
    """One transaction per request: a slow broker must not cost the others theirs."""
    due = (
        ErasureRequest.status == "running",
        ErasureRequest.publish_after <= now,
        ErasureRequest.attempts < settings.ERASURE_MAX_ATTEMPTS,
    )
    async with session_factory() as db:
        ids = (await db.execute(select(ErasureRequest.id).where(*due).limit(100))).scalars().all()
    for request_id in ids:
        async with session_factory() as db:
            request = (
                await db.execute(
                    select(ErasureRequest)
                    .where(ErasureRequest.id == request_id, *due)
                    .with_for_update(skip_locked=True)
                )
            ).scalar_one_or_none()
            if request is None:  # answered, or another replica has it
                continue
            _finish_if_answered(request, now)
            if request.status != "completed":
                try:
                    await publish(
                        SERVICE,
                        DELETION_TOPIC,
                        f"deletion:{request.id}",
                        {"request_id": str(request.id), "user_id": str(request.user_id)},
                    )
                except Exception as exc:  # noqa: BLE001 - stays unpublished, so it is retried
                    logger.error(
                        "could not publish deletion %s: %s", request.id, type(exc).__name__
                    )
                    continue
                request.last_published_at = now
                request.attempts += 1
                wait = settings.ERASURE_RETRY_SECONDS * 2 ** min(request.attempts - 1, 20)
                request.publish_after = now + timedelta(seconds=min(wait, 86400))
            await db.commit()


async def _check_overdue(session_factory, now: datetime) -> None:
    cutoff = now - timedelta(hours=settings.ERASURE_DEADLINE_HOURS)
    billing_cutoff = now - timedelta(minutes=settings.ERASURE_BILLING_ALERT_MINUTES)
    open_states = ErasureRequest.status.in_(("scheduled", "running"))
    async with session_factory() as db:
        overdue = (
            (
                await db.execute(
                    select(ErasureRequest).where(open_states, ErasureRequest.execute_after < cutoff)
                )
            )
            .scalars()
            .all()
        )
        stuck = (
            (
                await db.execute(
                    select(ErasureRequest.id).where(
                        open_states, ErasureRequest.billing_failing_since <= billing_cutoff
                    )
                )
            )
            .scalars()
            .all()
        )
    OVERDUE.set(len(overdue))
    BILLING_FAILING.set(len(stuck))
    for request in overdue:
        if request.status == "scheduled":
            logger.error("erasure %s overdue; it could not start", request.id)
            continue
        missing = sorted(set(settings.ERASURE_SERVICES) - set(request.answers))
        logger.error("erasure %s overdue; no answer from %s", request.id, missing)
    for request_id in stuck:
        logger.error("erasure %s: the subscription is still not stopped", request_id)


async def run_once(
    session_factory, now: datetime | None = None, publish=publish_json, billing=None
) -> None:
    now = now or utcnow()
    await _start_due(session_factory, now)
    await _sync_due_billing(session_factory, now, billing)
    await _publish_pending(session_factory, now, publish)
    await _check_overdue(session_factory, now)


async def record_answer(session_factory, raw: bytes, now: datetime | None = None) -> None:
    """Store one service's proof of deletion."""
    payload = event_payload(raw)
    if payload is None or payload.get("service") not in settings.ERASURE_SERVICES:
        logger.error("ignoring unusable %s event", ERASED_TOPIC)
        return
    now = now or utcnow()
    async with session_factory() as db:
        request = (
            await db.execute(
                select(ErasureRequest)
                .where(ErasureRequest.id == uuid.UUID(payload["request_id"]))
                .with_for_update()
            )
        ).scalar_one_or_none()
        if (
            request is None
            or str(request.user_id) != payload["user_id"]
            or request.status != "running"
        ):
            return
        summary = payload.get("summary") or {}
        if summary.get("remaining") != 0:
            logger.error("erasure %s: %s still holds rows", request.id, payload["service"])
            return
        request.answers = {
            **request.answers,
            payload["service"]: {"at": now.isoformat(), "summary": summary},
        }
        _finish_if_answered(request, now)
        await db.commit()


async def build_export(
    db, user_id: uuid.UUID, client: httpx.AsyncClient
) -> tuple[DataExport, list[str]]:
    """Collect the parts not yet held. Returns the export and who did not answer.

    Each service is asked with a token that names this one user.
    """
    now = utcnow()
    row = await db.get(DataExport, user_id, with_for_update=True)
    if row is None or row.expires_at <= now:
        if row is None:
            row = DataExport(user_id=user_id)
            db.add(row)
        row.created_at = now
        row.expires_at = now + timedelta(hours=settings.EXPORT_TTL_HOURS)
        row.parts = {}

    parts = dict(row.parts)
    parts[SERVICE] = await export(db, PRIVACY, user_id)

    async def fetch(service: str) -> None:
        try:
            response = await client.get(
                f"{SERVICE_URLS[service]}{EXPORT_PATH}/{user_id}",
                headers={
                    "Authorization": f"Bearer {TokenManager.create_internal_token(user_id)}",
                    "Host": _INTERNAL_HOST,
                },
            )
            response.raise_for_status()
            parts[service] = response.json()["data"]
        except (httpx.HTTPError, ValueError, KeyError):
            logger.warning("export: no answer from %s", service)

    await asyncio.gather(*(fetch(s) for s in settings.ERASURE_SERVICES if s not in parts))
    row.parts = parts
    await db.flush()
    return row, missing_parts(row)


def missing_parts(row: DataExport) -> list[str]:
    return sorted(set(settings.ERASURE_SERVICES) - set(row.parts))


def start_tasks(session_factory) -> list[asyncio.Task]:
    """The coordinator, the answer consumer and the retention purge."""

    async def tick() -> None:
        await run_once(session_factory)

    async def answers(raw: bytes) -> None:
        await record_answer(session_factory, raw)

    async def retention() -> None:
        async with session_factory() as db:
            await db.execute(delete(DataExport).where(DataExport.expires_at < utcnow()))
            # On its own: a purge that times out must not keep expired exports.
            await db.commit()
            await purge(db, PRIVACY)
            await db.commit()

    tasks = [
        asyncio.create_task(consume(ERASED_TOPIC, SERVICE, answers)),
        asyncio.create_task(every(3600, retention)),
    ]
    if settings.ERASURE_COORDINATOR_ENABLED:
        tasks.append(asyncio.create_task(every(settings.ERASURE_POLL_SECONDS, tick)))
    return tasks
