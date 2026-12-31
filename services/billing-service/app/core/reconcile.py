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
import time
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.metrics import CANCEL_DRIFT, RECONCILE_LAST_SUCCESS
from app.core.stripe_client import StripeClient, StripeError
from app.models import StripeCustomer, Subscription
from app.repositories import InvoiceRepository, SubscriptionRepository
from app.services import (
    CHARGING_STATUSES,
    ENDED_STATUSES,
    end_for_charge,
    has_access,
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


REFUND_WINDOW_SECONDS = 45 * 24 * 3600
# Listed by when a dispute was opened; the decision can take months.
DISPUTE_WINDOW_SECONDS = 180 * 24 * 3600


async def reconcile_cancellations(session: AsyncSession) -> dict:
    """Compare each user's access with Stripe and repair what differs. Runs from main.py on a timer.

    It also looks for paying Stripe customers that no user is known for, and ends subscriptions
    paid by
    charges refunded in the last 45 days or lost in disputes in the last 180 days. Returns the
    counts
    (also set as gauges) and the users charged by more than one subscription.
    """
    repo = SubscriptionRepository(session)
    counts = dict.fromkeys(
        ("still_billing", "unmatched", "unverifiable", "check_failed", "duplicate"), 0
    )
    duplicates: dict[str, list[str]] = {}
    repaired = 0

    # Step 1: read our copy (customer ids, subscription rows, access), then end the transaction.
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

    # Step 2: list the live subscriptions at Stripe and name each owner; unknown payers are alerted.
    # What Stripe holds, to find payers the database does not know about.
    listed: dict[UUID, set[str]] = {}
    complete = True
    try:
        for remote in await asyncio.to_thread(StripeClient.list_subscriptions):
            if remote.get("status") in ENDED_STATUSES:
                continue
            customer = remote["customer"]
            try:
                user_id = owners.get(customer) or await _owner(remote)
            except Exception:
                logger.exception("Could not name the owner of %s", remote["id"])
                counts["check_failed"] += 1
                continue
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

    # Step 3: check each user against Stripe, one at a time. A failure is counted; the run goes on.
    # What the loops below read is committed before each Stripe call.
    for user_id in sorted(set(rows) | set(owners.values()) | set(listed), key=str):
        # Stripe has nothing live for them and they have nothing to lose.
        if complete and user_id not in listed and not linked.get(user_id):
            continue
        try:
            customers = sorted(listed.get(user_id, set()))
            customers += await repo.get_customer_ids(user_id)
            invoice_ids = []
            if not customers and not stored.get(user_id):
                invoice_ids = await InvoiceRepository(session).stripe_invoice_ids(user_id)
            await session.commit()
            for invoice_id in invoice_ids:
                found = await asyncio.to_thread(StripeClient.invoice_customer, invoice_id)
                if found:
                    customers.append(found)
            if not customers and not stored.get(user_id):
                logger.warning("User %s has no Stripe record to check", user_id)
                counts["unverifiable"] += 1
                continue
            result = await sync_access(repo, None, user_id=user_id, more_customers=customers)
            charging = sorted(s["id"] for s in result.subs if s.get("status") in CHARGING_STATUSES)
            await session.commit()
        except Exception:
            # One user must not end the run: everybody after them needs it too.
            await session.rollback()
            logger.exception("Reconciliation failed for user %s", user_id)
            counts["check_failed"] += 1
            continue
        if result.changed:
            repaired += 1
            logger.warning("Reconciliation repaired the subscription of user %s", user_id)
        if not result.subs:
            counts["unverifiable"] += 1
        if result.still_billed:
            logger.error(
                "ALERT user %s cancelled here but Stripe still bills %s",
                user_id,
                result.still_billed,
            )
            counts["still_billing"] += 1
        if len(charging) > 1:
            logger.error("ALERT user %s is charged by %s", user_id, charging)
            duplicates[str(user_id)] = charging
            counts["duplicate"] += 1

    # Step 4: end subscriptions paid by charges that were refunded or lost in a dispute.
    # A refund or dispute event Stripe gave up on is found here. Monthly plans:
    # anything about the running period was made within this window.
    now = int(time.time())
    try:
        returned = await asyncio.to_thread(
            StripeClient.returned_charges,
            now - REFUND_WINDOW_SECONDS,
            now - DISPUTE_WINDOW_SECONDS,
        )
    except StripeError as exc:
        logger.error("Reconciliation could not list refunds and disputes: %s", exc)
        counts["check_failed"] += 1
        returned = []
    for charge_id, lost, refunded_at in returned:
        try:
            ended = await end_for_charge(repo, charge_id, lost=lost, refunded_at=refunded_at)
            await session.commit()
        except Exception:
            await session.rollback()
            logger.exception("Reconciliation failed for charge %s", charge_id)
            counts["check_failed"] += 1
            continue
        if ended:
            repaired += 1
            logger.warning("Reconciliation stopped the subscription paid by charge %s", charge_id)

    # Step 5: publish the counts as gauges and record when this run succeeded.
    for state, value in counts.items():
        CANCEL_DRIFT.labels(state=state).set(value)
    RECONCILE_LAST_SUCCESS.set_to_current_time()
    return {**counts, "duplicates": duplicates, "repaired": repaired}
