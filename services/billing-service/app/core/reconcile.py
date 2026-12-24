"""Bring every user who could differ from Stripe in line, and report the rest.

Gauge ``billing_stripe_cancel_drift`` states:
  * ``still_billing``  Stripe renews it though it was cancelled here, or gives no access;
  * ``unmatched``      a paying Stripe customer that no user can be named for;
  * ``unverifiable``   no Stripe record to check against (not alerted);
  * ``check_failed``   Stripe could not be asked;
  * ``duplicate``      one user charged by two subscriptions (never auto-refunded).
``repaired`` (returned, not a state) counts rows made to match Stripe.

Users are checked one at a time, to stay within Stripe's rate limits.
"""

import asyncio
import logging
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.metrics import CANCEL_DRIFT
from app.core.stripe_client import StripeClient, StripeError
from app.models import StripeCustomer, Subscription
from app.repositories import InvoiceRepository, SubscriptionRepository
from app.services import (
    CHARGING_STATUSES,
    ENDED_STATUSES,
    has_access,
    is_renewing,
    sync_access,
)

logger = logging.getLogger(__name__)


def _uuid(value: object) -> UUID | None:
    try:
        return UUID(str(value))
    except ValueError:
        return None


async def _owner(remote: dict) -> UUID | None:
    """The user a Stripe subscription was bought by: exact ids we wrote, never a guess."""
    user_id = _uuid((remote.get("metadata") or {}).get("user_id"))
    if user_id:
        return user_id
    checkout = await asyncio.to_thread(
        StripeClient.find_checkout_session_for_subscription, remote["id"]
    )
    user_id = _uuid((checkout or {}).get("client_reference_id"))
    if user_id:
        return user_id
    return _uuid(await asyncio.to_thread(StripeClient.customer_user_id, remote["customer"]))


async def reconcile_cancellations(session: AsyncSession) -> dict:
    repo = SubscriptionRepository(session)
    counts = dict.fromkeys(
        ("still_billing", "unmatched", "unverifiable", "check_failed", "duplicate"), 0
    )
    duplicates: dict[str, list[str]] = {}
    repaired = 0

    owners = dict(
        (
            await session.execute(select(StripeCustomer.stripe_customer_id, StripeCustomer.user_id))
        ).all()
    )
    rows = {
        row.user_id: row for row in (await session.execute(select(Subscription))).scalars().all()
    }
    linked = {u: (has_access(r) or r.legacy_cancel_suspect) for u, r in rows.items()}
    stored = {u: r.stripe_subscription_id for u, r in rows.items()}
    # Do not keep a transaction open across the Stripe calls below.
    await session.rollback()

    # What Stripe holds, to find payers the database does not know about.
    listed: dict[UUID, set[str]] = {}
    complete = True
    try:
        for remote in await asyncio.to_thread(StripeClient.list_subscriptions):
            if remote.get("status") in ENDED_STATUSES:
                continue
            customer = remote["customer"]
            user_id = owners.get(customer) or await _owner(remote)
            if user_id:
                listed.setdefault(user_id, set()).add(customer)
            elif remote.get("status") in CHARGING_STATUSES:
                logger.error(
                    "ALERT Stripe charges customer %s (%s) for nobody known here",
                    customer,
                    remote["id"],
                )
                counts["unmatched"] += 1
    except StripeError as exc:
        logger.error("Reconciliation could not list Stripe subscriptions: %s", exc)
        counts["check_failed"] += 1
        complete = False

    for user_id in sorted(set(rows) | set(owners.values()) | set(listed), key=str):
        # Stripe has nothing live for them and they have nothing to lose.
        if complete and user_id not in listed and not linked.get(user_id):
            continue
        try:
            customers = sorted(listed.get(user_id, set()))
            customers += await repo.get_customer_ids(user_id)
            if not customers and not stored.get(user_id):
                for invoice_id in await InvoiceRepository(session).stripe_invoice_ids(user_id):
                    found = await asyncio.to_thread(StripeClient.invoice_customer, invoice_id)
                    if found:
                        customers.append(found)
            if not customers and not stored.get(user_id):
                logger.warning("User %s has no Stripe record to check", user_id)
                counts["unverifiable"] += 1
                continue
            # The user's lock before any insert, the order every writer keeps.
            await repo.lock_user(user_id)
            for customer in customers[1:]:
                await repo.add_customer_id(user_id, customer)
            result = await sync_access(repo, customers[0] if customers else None, user_id=user_id)
            row = result.row
            renewing = [s["id"] for s in result.subs if is_renewing(s)]
            charging = sorted(s["id"] for s in result.subs if s.get("status") in CHARGING_STATUSES)
            # Read before the commit expires the row.
            still_billed = bool(
                renewing and (row is None or row.legacy_cancel_suspect or not has_access(row))
            )
            await session.commit()
        except StripeError as exc:
            await session.rollback()
            logger.error("Reconciliation failed for user %s: %s", user_id, exc)
            counts["check_failed"] += 1
            continue
        if result.changed:
            repaired += 1
            logger.warning("Reconciliation repaired the subscription of user %s", user_id)
        if not result.subs:
            counts["unverifiable"] += 1
        if still_billed:
            logger.error(
                "ALERT user %s cancelled here but Stripe still bills %s", user_id, renewing
            )
            counts["still_billing"] += 1
        if len(charging) > 1:
            logger.error("ALERT user %s is charged by %s", user_id, charging)
            duplicates[str(user_id)] = charging
            counts["duplicate"] += 1

    for state, value in counts.items():
        CANCEL_DRIFT.labels(state=state).set(value)
    return {**counts, "duplicates": duplicates, "repaired": repaired}
