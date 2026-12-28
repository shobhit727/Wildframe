"""Deliver the mail recorded in ``account_mails`` (ADR-0032).

A row is written in the transaction of the change that causes it. This worker
hands each one to notification-service, which speaks SMTP, and retries with
growing waits until it is accepted or given up.
"""

import asyncio
import base64
import hashlib
import hmac
import logging
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import httpx
from prometheus_client import Counter, Gauge
from sqlalchemy import delete, func, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.settings import settings
from app.models import AccountMail
from app.repositories import UserRepository
from app.security import TokenManager

logger = logging.getLogger(__name__)

VERIFY_EMAIL = "verify_email"
PASSWORD_CHANGED = "password_changed"

# Longer than the HTTP call, so a second replica leaves a row in flight alone.
LEASE = timedelta(seconds=60)
MAX_WAIT = timedelta(hours=1)
BATCH = 20

MAILS = Counter("auth_mail_total", "Account mails by outcome", ["kind", "outcome"])
DEAD = Gauge("auth_mail_dead", "Account mails given up on; each needs an operator")
OLDEST = Gauge("auth_mail_oldest_pending_seconds", "Age of the oldest mail not yet sent")


class Undeliverable(Exception):
    """Retrying cannot help."""


Send = Callable[[dict[str, str]], Awaitable[None]]


def queue(db: AsyncSession, kind: str, email: str, user_id: uuid.UUID | None = None) -> None:
    """Record a mail; it is sent only if the caller's transaction commits."""
    db.add(AccountMail(kind=kind, email=email, user_id=user_id))


def link_token(kind: str, mail_id: uuid.UUID) -> str:
    """The secret in a mail's link: derivable again for a retry, never stored."""
    digest = hmac.new(
        settings.MAIL_TOKEN_KEY.encode(), f"{kind}:{mail_id}".encode(), hashlib.sha256
    ).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


async def send_to_notification_service(message: dict[str, str]) -> None:
    async with httpx.AsyncClient(timeout=20) as client:
        response = await client.post(
            f"{settings.NOTIFICATION_SERVICE_URL}/internal/mail",
            json=message,
            headers={"Authorization": f"Bearer {TokenManager.create_service_token()}"},
        )
    if response.status_code == 422:
        raise Undeliverable()
    response.raise_for_status()


async def _message(db: AsyncSession, mail: AccountMail) -> dict[str, str] | None:
    """What to send, or None when nobody should get this mail."""
    users = UserRepository(db)
    if mail.user_id is None:
        user = await users.get_by_email(mail.email)  # active accounts only
    else:
        user = await users.get_by_id(mail.user_id)
    if user is None or not user.is_active:
        return None
    mail.user_id = user.id
    message = {"id": str(mail.id), "template": mail.kind, "to": mail.email}
    if mail.kind == VERIFY_EMAIL:
        if user.email_verified or user.email != mail.email:
            return None
        token = link_token(mail.kind, mail.id)
        mail.token_hash = token_hash(token)
        mail.expires_at = mail.expires_at or datetime.now(UTC) + timedelta(
            hours=settings.EMAIL_VERIFICATION_EXPIRATION_HOURS
        )
        message["link"] = f"{settings.PUBLIC_WEB_URL}/verify-email#token={token}"
    return message


async def _claim(db: AsyncSession, mail_id: uuid.UUID, now: datetime) -> bool:
    result = await db.execute(
        update(AccountMail)
        .where(
            AccountMail.id == mail_id,
            AccountMail.status == "pending",
            AccountMail.next_attempt_at <= now,
        )
        .values(next_attempt_at=now + LEASE, attempts=AccountMail.attempts + 1)
    )
    await db.commit()
    return cast(CursorResult[Any], result).rowcount == 1


async def _deliver(db: AsyncSession, mail_id: uuid.UUID, send: Send) -> None:
    mail = await db.get(AccountMail, mail_id, populate_existing=True)
    if mail is None:
        return
    kind, attempts = mail.kind, mail.attempts
    message = await _message(db, mail)
    if message is None:
        await db.delete(mail)
        await db.commit()
        return
    await db.commit()  # the link must work by the time it arrives
    now = datetime.now(UTC)
    try:
        await send(message)
    except Exception as exc:  # noqa: BLE001 - every failure is retried or listed
        created = mail.created_at.replace(tzinfo=mail.created_at.tzinfo or UTC)
        dead = isinstance(exc, Undeliverable) or (
            attempts >= settings.MAIL_MAX_ATTEMPTS
            and now - created > timedelta(hours=settings.MAIL_GIVE_UP_HOURS)
        )
        if dead:
            mail.status = "dead"
        else:
            mail.next_attempt_at = now + min(
                timedelta(seconds=15 * 2 ** min(attempts, 12)), MAX_WAIT
            )
        MAILS.labels(kind, "dead" if dead else "retry").inc()
        # Never the exception text: it can carry the address or the request body.
        logger.log(
            logging.ERROR if dead else logging.WARNING,
            "mail %s (%s) not sent: %s",
            mail_id,
            kind,
            type(exc).__name__,
        )
    else:
        mail.status = "sent"
        mail.sent_at = now
        MAILS.labels(kind, "sent").inc()
    await db.commit()


async def run_once(
    sessions: async_sessionmaker[AsyncSession], send: Send = send_to_notification_service
) -> None:
    """Send what is due, then tidy up and measure."""
    now = datetime.now(UTC)
    async with sessions() as db:
        due = (
            await db.execute(
                select(AccountMail.id)
                .where(AccountMail.status == "pending", AccountMail.next_attempt_at <= now)
                .order_by(AccountMail.next_attempt_at)
                .limit(BATCH)
            )
        ).scalars()
        for mail_id in list(due):
            if await _claim(db, mail_id, now):
                await _deliver(db, mail_id, send)
        await db.execute(
            delete(AccountMail).where(
                AccountMail.status == "sent",
                AccountMail.sent_at < now - timedelta(days=settings.MAIL_KEEP_SENT_DAYS),
            )
        )
        await db.commit()
        counted = await db.execute(
            select(func.count()).select_from(AccountMail).where(AccountMail.status == "dead")
        )
        DEAD.set(counted.scalar_one())
        oldest = (
            await db.execute(
                select(func.min(AccountMail.created_at)).where(AccountMail.status == "pending")
            )
        ).scalar_one()
        OLDEST.set(
            (now - oldest.replace(tzinfo=oldest.tzinfo or UTC)).total_seconds() if oldest else 0
        )


async def run_mail_worker(sessions: async_sessionmaker[AsyncSession]) -> None:
    """Never gives up: a failed pass is logged and the next one tries again."""
    while True:
        try:
            await run_once(sessions)
        except Exception as exc:  # noqa: BLE001
            logger.error("mail pass failed (%s)", type(exc).__name__)
        await asyncio.sleep(settings.MAIL_POLL_SECONDS)
