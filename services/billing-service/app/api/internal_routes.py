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
from app.repositories import (
    CardCountryRepository,
    PurchaseRepository,
    SubscriptionRepository,
)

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
) -> dict[str, bool | str | None]:
    """Whether this account has a live paid plan or bought this title, and its card's country."""
    sub = await SubscriptionRepository(db).get_by_user(user_id)
    subscribed = bool(
        sub
        and sub.tier == RevenueTier.SVOD
        and sub.status == SubscriptionStatus.ACTIVE
        and sub.is_active
    )
    purchased = (
        content_id is not None
        and await PurchaseRepository(db).live_purchase(user_id, content_id) is not None
    )
    customers = await SubscriptionRepository(db).get_customer_ids(user_id)
    card_country = await CardCountryRepository(db).latest([f"user:{user_id}", *customers])
    return {"subscribed": subscribed, "purchased": purchased, "card_country": card_country}
