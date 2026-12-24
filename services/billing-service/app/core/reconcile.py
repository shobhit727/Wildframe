"""Compare billing rows with Stripe, repair what is certain, report the rest.

Gauge ``billing_stripe_cancel_drift`` states:
  * ``still_billing``  cancelled here, Stripe renews it (never re-granted here);
  * ``unverifiable``   no Stripe record to check against (not alerted);
  * ``check_failed``   Stripe could not be asked;
  * ``duplicate``      one user charged by two subscriptions (never auto-refunded).
``repaired`` (returned, not a state) counts rows made to match Stripe: access
ended because Stripe says the subscription ended, or the pending cancellation and
period end copied from Stripe.
"""

import asyncio
import logging
from datetime import datetime

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.metrics import CANCEL_DRIFT
from app.core.stripe_client import StripeClient, StripeError
from app.models import RevenueTier, Subscription, SubscriptionStatus
from app.repositories import SubscriptionRepository
from app.services import CHARGING_STATUSES, ENDED_STATUSES, apply_access, has_access

logger = logging.getLogger(__name__)


async def reconcile_cancellations(session: AsyncSession) -> dict:
    rows = (
        await session.execute(
            select(
                Subscription.user_id,
                Subscription.stripe_subscription_id,
                Subscription.status,
                Subscription.cancel_at_period_end,
                Subscription.updated_at,
            ).where(
                or_(
                    Subscription.status == SubscriptionStatus.CANCELLED,
                    Subscription.cancel_at_period_end.is_(True),
                    Subscription.tier != RevenueTier.AVOD,
                )
            )
        )
    ).all()
    repo = SubscriptionRepository(session)
    customers = {row.user_id: await repo.get_customer_ids(row.user_id) for row in rows}
    # Do not keep a transaction open across the Stripe calls below.
    await session.rollback()

    counts = {"still_billing": 0, "unverifiable": 0, "check_failed": 0, "duplicate": 0}
    duplicates: dict[str, list[str]] = {}
    repaired = 0
    for user_id, stored_id, status, pending, seen_at in rows:
        try:
            found = await asyncio.to_thread(
                StripeClient.find_subscriptions,
                customers[user_id],
                [stored_id] if stored_id else [],
            )
        except StripeError as exc:
            logger.error("Cancellation reconciliation failed for user %s: %s", user_id, exc)
            counts["check_failed"] += 1
            continue
        by_id = {s["id"]: s for s in found}
        charging = sorted(i for i, s in by_id.items() if s.get("status") in CHARGING_STATUSES)
        if len(charging) > 1:
            logger.error("ALERT user %s is charged by %s", user_id, charging)
            duplicates[str(user_id)] = charging
            counts["duplicate"] += 1

        if not found and (status == SubscriptionStatus.ACTIVE or not stored_id):
            counts["unverifiable"] += 1
        changed = await _repair(session, user_id, stored_id, seen_at, found)
        repaired += changed
        if status == SubscriptionStatus.CANCELLED and not changed:
            renewing = [i for i in charging if not by_id[i].get("cancel_at_period_end")]
            if renewing:
                logger.error("User %s cancelled here but Stripe still bills %s", user_id, renewing)
                counts["still_billing"] += 1

    for state, value in counts.items():
        CANCEL_DRIFT.labels(state=state).set(value)
    return {**counts, "duplicates": duplicates, "repaired": repaired}


async def _repair(
    session: AsyncSession, user_id, stored_id: str | None, seen_at: datetime, subs: list[dict]
) -> int:
    """Make a row match Stripe, unless it changed while we were asking."""
    repo = SubscriptionRepository(session)
    for sub_id in sorted(s["id"] for s in subs if s.get("status") in ENDED_STATUSES):
        await repo.lock_stripe_subscription(sub_id)
        await repo.save_stripe_state(sub_id, None, True)
    row = await repo.get_by_user_for_update(user_id)
    changed = False
    if row and row.updated_at == seen_at and (stored_id or has_access(row)):
        changed = await apply_access(repo, row, subs, had_access=has_access(row), regrant_own=False)
    await session.commit()
    if changed:
        logger.warning("Reconciliation repaired the subscription of user %s", user_id)
    return int(changed)
