"""Find users who cancelled here but are still being charged by Stripe.

States of the ``billing_stripe_cancel_drift`` gauge:
  * ``still_billing``  Stripe has a live subscription with no cancellation set;
  * ``unverifiable``   cancelled here, but no Stripe subscription can be found;
  * ``check_failed``   Stripe could not be asked;
  * ``duplicate``      one user charged by two subscriptions (listed under ``duplicates``).
All paid rows are checked for duplicates.
Read-only: it reports, it never changes Stripe or the database.
"""

import asyncio
import logging

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.metrics import CANCEL_DRIFT
from app.core.stripe_client import StripeClient, StripeError
from app.models import RevenueTier, Subscription, SubscriptionStatus
from app.services import CHARGING_STATUSES

logger = logging.getLogger(__name__)


async def reconcile_cancellations(session: AsyncSession) -> dict:
    rows = (
        await session.execute(
            select(
                Subscription.user_id,
                Subscription.stripe_subscription_id,
                Subscription.status,
                Subscription.cancel_at_period_end,
            ).where(
                or_(
                    Subscription.status == SubscriptionStatus.CANCELLED,
                    Subscription.cancel_at_period_end.is_(True),
                    Subscription.tier != RevenueTier.AVOD,
                )
            )
        )
    ).all()
    # Do not keep a transaction open across the Stripe calls below.
    await session.rollback()

    counts = {"still_billing": 0, "unverifiable": 0, "check_failed": 0, "duplicate": 0}
    duplicates: dict[str, list[str]] = {}
    for user_id, stored_id, status, pending in rows:
        try:
            live = await asyncio.to_thread(StripeClient.find_live_subscriptions, user_id, stored_id)
        except StripeError as exc:
            logger.error("Cancellation reconciliation failed for user %s: %s", user_id, exc)
            counts["check_failed"] += 1
            continue
        charging = sorted(s["id"] for s in live if s.get("status") in CHARGING_STATUSES)
        if len(charging) > 1:
            logger.error("ALERT user %s is charged by %s", user_id, charging)
            duplicates[str(user_id)] = charging
            counts["duplicate"] += 1
        cancelled_here = status == SubscriptionStatus.CANCELLED or pending
        renewing = [
            s["id"]
            for s in live
            if s.get("status") in CHARGING_STATUSES and not s.get("cancel_at_period_end")
        ]
        if cancelled_here and renewing:
            logger.error("User %s cancelled here but Stripe still bills %s", user_id, renewing)
            counts["still_billing"] += 1
        elif not live and not stored_id and status == SubscriptionStatus.CANCELLED:
            counts["unverifiable"] += 1

    for state, value in counts.items():
        CANCEL_DRIFT.labels(state=state).set(value)
    return {**counts, "duplicates": duplicates}
