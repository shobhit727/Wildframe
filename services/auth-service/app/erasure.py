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
from sqlalchemy import delete, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession
from wildframe_compliance.erasure import (
    DELETION_TOPIC,
    ERASED_TOPIC,
    EXPORT_PATH,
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

logger = logging.getLogger(__name__)

SERVICE = "auth-service"
OVERDUE = Gauge(
    "wildframe_erasure_overdue_requests",
    "Account deletions still missing a service's answer after the deadline",
)

_CONSENT_PROOF = "proof of what was consented to; the id no longer leads to a person"
_NO_NETWORK_ID = {"ip_address": None, "user_agent": None}

PRIVACY = PrivacyMap(
    service=SERVICE,
    rules=(
        Delete(User, column="id"),
        Delete(RefreshToken),
        Delete(TokenBlacklist),
        Delete(AgeVerification),
        Delete(UserModerationState),
        Anonymise(
            LoginAudit,
            {"email": None, "user_agent": None},
            reason="security log; removed after LOGIN_AUDIT_RETENTION_DAYS",
        ),
        Anonymise(
            SecurityAudit,
            {"details": None},
            reason="security log; removed after SECURITY_AUDIT_RETENTION_DAYS",
        ),
        Anonymise(ConsentRecord, _NO_NETWORK_ID, reason=_CONSENT_PROOF),
        Anonymise(ConsentRecordArchive, _NO_NETWORK_ID, reason=_CONSENT_PROOF),
    ),
    expiries=(
        Expire(LoginAudit, "created_at", "LOGIN_AUDIT_RETENTION_DAYS", 365),
        Expire(SecurityAudit, "created_at", "SECURITY_AUDIT_RETENTION_DAYS", 365),
        Expire(RefreshToken, "expires_at", "EXPIRED_TOKEN_RETENTION_DAYS", 30),
        Expire(TokenBlacklist, "expires_at", "EXPIRED_TOKEN_RETENTION_DAYS", 30),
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


async def _erase_own_data(db, request: ErasureRequest, now: datetime) -> None:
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
    if set(settings.ERASURE_SERVICES) <= set(request.answers):
        request.status = "completed"
        request.completed_at = now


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
                await db.commit()
        except Exception:  # noqa: BLE001 - one account must not hold back the rest
            logger.exception("erasure %s could not start; will retry", request_id)


async def _publish_pending(session_factory, now: datetime, publish) -> None:
    async with session_factory() as db:
        requests = (
            (
                await db.execute(
                    select(ErasureRequest)
                    .where(
                        ErasureRequest.status == "running",
                        ErasureRequest.publish_after <= now,
                        ErasureRequest.attempts < settings.ERASURE_MAX_ATTEMPTS,
                    )
                    .limit(100)
                    .with_for_update(skip_locked=True)
                )
            )
            .scalars()
            .all()
        )
        for request in requests:
            _finish_if_answered(request, now)
            if request.status == "completed":
                continue
            try:
                await publish(
                    SERVICE,
                    DELETION_TOPIC,
                    f"deletion:{request.id}",
                    {"request_id": str(request.id), "user_id": str(request.user_id)},
                )
            except Exception:  # noqa: BLE001 - stays unpublished, so it is retried
                logger.exception("could not publish deletion %s", request.id)
                continue
            request.last_published_at = now
            request.attempts += 1
            wait = settings.ERASURE_RETRY_SECONDS * 2 ** min(request.attempts - 1, 20)
            request.publish_after = now + timedelta(seconds=min(wait, 86400))
        await db.commit()


async def _check_overdue(session_factory, now: datetime) -> None:
    cutoff = now - timedelta(hours=settings.ERASURE_DEADLINE_HOURS)
    async with session_factory() as db:
        overdue = (
            (
                await db.execute(
                    select(ErasureRequest).where(
                        ErasureRequest.status == "running", ErasureRequest.execute_after < cutoff
                    )
                )
            )
            .scalars()
            .all()
        )
    OVERDUE.set(len(overdue))
    for request in overdue:
        missing = sorted(set(settings.ERASURE_SERVICES) - set(request.answers))
        logger.error("erasure %s overdue; no answer from %s", request.id, missing)


async def run_once(session_factory, now: datetime | None = None, publish=publish_json) -> None:
    now = now or utcnow()
    await _start_due(session_factory, now)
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
    db, user_id: uuid.UUID, authorization: str, host: str, client: httpx.AsyncClient
) -> tuple[DataExport, list[str]]:
    """Collect the parts not yet held. Returns the export and who did not answer.

    Each service is asked with the user's own token, so it can only ever hand
    out that user's rows.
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
                f"http://{service}:8000{EXPORT_PATH}",
                headers={"Authorization": authorization, "Host": host},
            )
            response.raise_for_status()
            parts[service] = response.json()["data"]
        except (httpx.HTTPError, ValueError, KeyError):
            logger.warning("export: no answer from %s", service, exc_info=True)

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
            await purge(db, PRIVACY)
            await db.execute(delete(DataExport).where(DataExport.expires_at < utcnow()))
            await db.commit()

    return [
        asyncio.create_task(every(settings.ERASURE_POLL_SECONDS, tick)),
        asyncio.create_task(consume(ERASED_TOPIC, SERVICE, answers)),
        asyncio.create_task(every(3600, retention)),
    ]
