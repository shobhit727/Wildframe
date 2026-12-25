"""Messages other services send, for example about a copyright notice.

Callers present ``X-Internal-Token``; the gateway has no route to these paths.
E-mail to an outside address is sent and not stored.
"""

import hmac
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Security
from fastapi.security import APIKeyHeader
from pydantic import BaseModel, Field, model_validator

from app.api.notification_routes import get_notif_service
from app.channels import ChannelUnavailable, DeliveryError, EmailChannel
from app.core.settings import settings
from app.models import Notification
from app.services import NotificationService

internal_token = APIKeyHeader(name="X-Internal-Token", auto_error=False)


def require_internal_token(
    x_internal_token: Annotated[str | None, Security(internal_token)],
) -> None:
    expected = settings.INTERNAL_API_TOKEN
    if not expected:
        raise HTTPException(status_code=503, detail="Internal API is not configured")
    if not hmac.compare_digest((x_internal_token or "").encode(), expected.encode()):
        raise HTTPException(status_code=401, detail="Unauthorized")


router = APIRouter(
    prefix="/api/v1/internal",
    tags=["internal"],
    dependencies=[Depends(require_internal_token)],
)


class InternalMessage(BaseModel):
    """One message: an e-mail to an address, or an in-app note to an account."""

    channel: Literal["email", "in-app"]
    # One address only: no spaces, commas or line breaks to add recipients with.
    email_address: str | None = Field(None, max_length=254, pattern=r"^[^@\s,;<>]+@[^@\s,;<>]+$")
    user_id: UUID | None = None
    title: str = Field(..., min_length=1, max_length=200)
    message: str = Field(..., min_length=1, max_length=20000)
    event_id: UUID

    @model_validator(mode="after")
    def _has_recipient(self) -> "InternalMessage":
        if self.channel == "email" and self.email_address is None:
            raise ValueError("email_address is required")
        if self.channel == "in-app" and self.user_id is None:
            raise ValueError("user_id is required")
        return self


@router.post("/messages")
async def send_message(
    body: InternalMessage,
    service: Annotated[NotificationService, Depends(get_notif_service)],
) -> dict:
    """One attempt: the caller keeps the message and retries.

    These are notices a person must get, so preferences do not apply.
    """
    if body.channel == "in-app":
        assert body.user_id is not None
        return await service.send_required_in_app(
            body.user_id, body.title, body.message, body.event_id
        )
    if not service.reserve_email():
        raise HTTPException(status_code=503, detail="E-mail quota is used up")
    note = Notification(id=uuid4(), title=body.title, message=body.message, channel="email")
    try:
        await EmailChannel().deliver(note, recipient=body.email_address)
    except (ChannelUnavailable, DeliveryError) as exc:
        raise HTTPException(status_code=503, detail="E-mail cannot be sent now") from exc
    return {"status": "sent"}
