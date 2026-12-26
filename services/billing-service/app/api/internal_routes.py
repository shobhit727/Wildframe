"""Service-to-service routes. Callers present ``X-Internal-Token``; the gateway
does not forward these paths."""

import hmac
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Security
from fastapi.security import APIKeyHeader
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.settings import settings
from app.models import RevenueTier, SubscriptionStatus
from app.repositories import InvoiceRepository, PurchaseRepository, SubscriptionRepository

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


@router.get("/entitlements/{user_id}")
async def entitlements(
    user_id: UUID,
    db: Annotated[AsyncSession, Depends(get_db)],
    content_id: UUID | None = None,
) -> dict[str, bool]:
    """Whether this account has a live paid plan, or bought this title."""
    sub = await SubscriptionRepository(db).get_by_user(user_id)
    subscribed = bool(
        sub
        and sub.tier == RevenueTier.SVOD
        and sub.status == SubscriptionStatus.ACTIVE
        and sub.is_active
    )
    purchased = False
    if content_id is not None:
        purchase = await PurchaseRepository(db).get_by_user_and_content(user_id, content_id)
        if purchase is not None and purchase.refunded_at is None:
            # A refund is recorded on the purchase's invoice. All of the money
            # back ends the access; part of it does not.
            invoice = await InvoiceRepository(db).get_by_purchase_id(purchase.id)
            purchased = invoice is None or invoice.refunded_amount < invoice.amount
    return {"subscribed": subscribed, "purchased": purchased}
