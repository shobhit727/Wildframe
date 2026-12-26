"""The personal data billing-service holds, and what account deletion does to it."""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession
from wildframe_compliance.erasure import Delete, Keep, PrivacyMap

from app.api.billing_routes import get_billing_service
from app.models import (
    CreatorPoolDistribution,
    Invoice,
    Milestone,
    PayoutLedger,
    PendingCheckout,
    Purchase,
    Refund,
    StripeCustomer,
    StripeSyncTicket,
    Subscription,
)


async def cancel_subscription(session: AsyncSession, user_id: UUID) -> None:
    """The same path as a user cancelling. A failure stops the erasure answer,
    so the coordinator asks again until billing has stopped."""
    await (await get_billing_service(session)).cancel_subscription(user_id)


_MONEY = "financial record kept for tax and accounting; holds no name or address"

PRIVACY = PrivacyMap(
    service="billing-service",
    before=(cancel_subscription,),
    rules=(
        Keep(Subscription, reason=_MONEY),
        Keep(StripeCustomer, reason="needed to stop and account for billing"),
        Delete(PendingCheckout),
        Delete(StripeSyncTicket),
        Keep(Purchase, reason=_MONEY),
        Keep(Invoice, reason=_MONEY),
        Keep(Refund, reason=_MONEY),
        Keep(CreatorPoolDistribution, reason=_MONEY, column="creator_id"),
        Keep(Milestone, reason=_MONEY, column="creator_id"),
        Keep(PayoutLedger, reason=_MONEY, column="creator_id"),
    ),
)
