"""Routes for our own services only. The gateway forwards nothing under /internal."""

import asyncio
import logging
import smtplib
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, status
from prometheus_client import Counter
from pydantic import BaseModel, EmailStr
from sqlalchemy.ext.asyncio import AsyncSession
from wildframe_auth import JWKSUnavailableError, JWTError, verify_token_with_jwks

from app import account_mail
from app.channels import send_smtp
from app.core.database import get_db
from app.core.settings import settings
from app.models import SentMail

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/internal", tags=["internal"], include_in_schema=False)

# The services that may have a mail sent.
MAIL_SENDERS = {"service:auth-service"}

MAILS = Counter("notification_account_mail_total", "Account mails by outcome", ["outcome"])


class AccountMailRequest(BaseModel):
    id: UUID
    template: Literal["verify_email", "password_changed"]
    to: EmailStr
    link: str | None = None


async def require_service(
    authorization: Annotated[str | None, Header(alias="Authorization")] = None,
) -> None:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Service token required")
    try:
        payload = await verify_token_with_jwks(
            authorization.removeprefix("Bearer "),
            audience="wildframe-internal",
            issuer=settings.JWT_ISSUER,
            url=settings.JWT_JWKS_URL,
            expected_type="service",
        )
    except JWKSUnavailableError as exc:
        raise HTTPException(503, "Token verification is unavailable") from exc
    except JWTError as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid service token") from exc
    if payload.get("sub") not in MAIL_SENDERS:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Not allowed to send mail")


@router.post("/mail", dependencies=[Depends(require_service)])
async def send_account_mail(
    request: AccountMailRequest, db: Annotated[AsyncSession, Depends(get_db)]
) -> dict:
    """200 once the mail server has it; 422 if it never will; 503 to try again."""
    if await db.get(SentMail, request.id) is not None:
        return {"status": "already_sent"}
    if not settings.SMTP_HOST:
        MAILS.labels("not_configured").inc()
        raise HTTPException(503, "Mail is not configured")
    message = account_mail.build(str(request.id), request.template, request.to, request.link)
    try:
        await asyncio.to_thread(send_smtp, message)
    except (smtplib.SMTPException, OSError) as exc:
        # Never the exception text: it can carry the address.
        logger.warning("account mail %s not sent: %s", request.id, type(exc).__name__)
        if _refused_for_good(exc):
            MAILS.labels("refused").inc()
            raise HTTPException(422, "The mail server refused this mail") from None
        MAILS.labels("failed").inc()
        raise HTTPException(503, "The mail server is unavailable") from None
    db.add(SentMail(id=request.id))
    await db.commit()
    MAILS.labels("sent").inc()
    return {"status": "sent"}


def _refused_for_good(exc: Exception) -> bool:
    """A permanent answer about this recipient; anything else is worth retrying."""
    if isinstance(exc, smtplib.SMTPRecipientsRefused):
        return all(code >= 500 for code, _ in exc.recipients.values())
    return False
