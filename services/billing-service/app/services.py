"""Billing service business logic — the Sustenance Engine core.

This module implements the economic model from PRODUCT_VISION.md:
  1. Revenue tiers: AVOD (free), SVOD ($7.99/mo), TVOD (per-title)
  2. >=55% creator share on SVOD revenue (contractual floor)
  3. Living-wage floor per region (guaranteed minimum per minute)
  4. Creator Pool redistribution (15% of net, pro-rata to below-floor)
  5. Milestone-Tranched funding (10/20/30/40 with kill clauses)
  6. Idempotent payout ledger (Stripe Connect transfers)

Invariant: the 55% creator share is calculated BEFORE platform costs.
A creator's *effective floor* is a minimum guarantee, not a cap — top
performers always earn their full pro-rata share above the floor.

State machine invariants (#190/#220/#482):
  - Subscription transitions: ACTIVE <-> CANCELLED. Access comes from Stripe
    through ``sync_access``; its tickets keep an older read from being written.
  - Invoice transitions: PENDING -> {PAID, FAILED}; FAILED -> {PAID,
    PENDING}; PAID -> REFUNDED; REFUNDED is terminal.
  - Tranche transitions: LOCKED -> {RELEASED, REVERTED}; RELEASED and
    REVERTED are terminal.
  - Payout transitions: ACCRUED -> {TRANSFERRING, FAILED}; TRANSFERRING ->
    {COMPLETED, FAILED}; FAILED -> TRANSFERRING (retry); COMPLETED is
    terminal. Keyed by the persisted ``PayoutStatus`` enum.
  All mutations go through ``validate_transition``, so every table must be
  keyed by the enum its rows actually persist.

Monetary invariants (#477/#478):
  - All amounts stored as Decimal (exact). Provider boundaries use
    integer minor units via ``to_minor_units`` / ``from_minor_units``.
  - Currency codes validated against ISO-4217 allowlist at financial
    boundaries (stripe_client, service methods, settings validator).
"""

import asyncio
import logging
import time
from datetime import datetime, timezone
from decimal import Decimal
import httpx
import stripe
from typing import Mapping, NamedTuple
from uuid import UUID

from app.core.datetime_utils import naive_utc_now
from app.core.metrics import CANCELLATION_FAILURES, DUPLICATE_SUBSCRIPTIONS
from app.core.money import from_minor_units, validate_currency
from app.core.settings import settings
from app.core.stripe_client import StripeClient, StripeError
from app.models import (
    CreatorPoolEntry,
    InvoiceStatus,
    Milestone,
    MilestoneStatus,
    MilestoneTranche,
    PayoutLedger,
    PayoutStatus,
    Purchase,
    Refund,
    RefundStatus,
    RevenueTier,
    Subscription,
    SubscriptionStatus,
    TrancheStatus,
)
from app.repositories import (
    CreatorPoolRepository,
    InvoiceRepository,
    MilestoneRepository,
    PayoutLedgerRepository,
    PurchaseRepository,
    RegionFloorRepository,
    RefundRepository,
    SubscriptionRepository,
    WebhookEventRepository,
)

# ---------------------------------------------------------------------------
# Price table (§3 of PRODUCT_VISION.md)
# ---------------------------------------------------------------------------

TIER_PRICES: dict[RevenueTier, Decimal] = {
    RevenueTier.AVOD: Decimal("0.00"),
    RevenueTier.SVOD: Decimal("7.99"),
    RevenueTier.TVOD: Decimal("0.00"),  # per-title, set at purchase time
}

# ≥55% of net SVOD revenue goes to creators. This is the contractual floor.
CREATOR_SHARE_PERCENTAGE = Decimal("0.55")

# Default Creator Pool percentage of net revenue (§2.2).
CREATOR_POOL_PERCENTAGE = Decimal("0.15")


class BillingError(Exception):
    """Base for billing-domain errors."""


class InvalidStateTransitionError(BillingError):
    """Raised when a state machine transition is not allowed."""


class TierInvalidError(BillingError):
    """Raised when an invalid tier is requested."""


class DuplicatePurchaseError(BillingError):
    """Raised on duplicate TVOD purchase (same user + content)."""


class DuplicatePayoutError(BillingError):
    """Raised when a payout with the same idempotency_key already exists
    with a different amount (real conflict). If same amount, it's a safe
    retry and the accrue is idempotent."""


class MilestoneKillError(BillingError):
    """Raised when trying to release a tranche on a killed milestone."""


class MilestoneAuthorizationError(BillingError):
    pass


# ---------------------------------------------------------------------------
# FSM transition tables (#190/#220)
# ---------------------------------------------------------------------------

SUBSCRIPTION_TRANSITIONS: Mapping[SubscriptionStatus, tuple[SubscriptionStatus, ...]] = {
    SubscriptionStatus.ACTIVE: (SubscriptionStatus.ACTIVE, SubscriptionStatus.CANCELLED),
    SubscriptionStatus.CANCELLED: (SubscriptionStatus.ACTIVE, SubscriptionStatus.CANCELLED),
}

INVOICE_TRANSITIONS: Mapping[InvoiceStatus, tuple[InvoiceStatus, ...]] = {
    InvoiceStatus.PENDING: (InvoiceStatus.PENDING, InvoiceStatus.PAID, InvoiceStatus.FAILED),
    InvoiceStatus.FAILED: (InvoiceStatus.FAILED, InvoiceStatus.PAID, InvoiceStatus.PENDING),
    InvoiceStatus.PAID: (InvoiceStatus.PAID, InvoiceStatus.REFUNDED),
    InvoiceStatus.REFUNDED: (InvoiceStatus.REFUNDED,),
}

TRANCHE_TRANSITIONS: Mapping[TrancheStatus, tuple[TrancheStatus, ...]] = {
    TrancheStatus.LOCKED: (TrancheStatus.LOCKED, TrancheStatus.RELEASED, TrancheStatus.REVERTED),
    TrancheStatus.RELEASED: (TrancheStatus.RELEASED,),
    TrancheStatus.REVERTED: (TrancheStatus.REVERTED,),
}

PAYOUT_TRANSITIONS: Mapping[PayoutStatus, tuple[PayoutStatus, ...]] = {
    PayoutStatus.ACCRUED: (
        PayoutStatus.ACCRUED,
        PayoutStatus.TRANSFERRING,
        PayoutStatus.FAILED,
    ),
    PayoutStatus.TRANSFERRING: (
        PayoutStatus.TRANSFERRING,
        PayoutStatus.COMPLETED,
        PayoutStatus.FAILED,
    ),
    # COMPLETED is terminal: funds moved, nothing further may change the row.
    PayoutStatus.COMPLETED: (PayoutStatus.COMPLETED,),
    # FAILED retries by re-attempting the transfer, not by re-accruing.
    PayoutStatus.FAILED: (PayoutStatus.FAILED, PayoutStatus.TRANSFERRING),
}


# Stripe statuses in which a subscription takes, or retries taking, money.
CHARGING_STATUSES = {"active", "trialing", "past_due"}


class AlreadySubscribed(BillingError):
    """A second subscription would charge the user twice."""


class CancellationFailed(BillingError):
    """Stripe did not accept the cancellation; nothing was recorded."""


def period_end(remote: Mapping) -> datetime | None:
    """End of the paid period as naive UTC (item level in newer Stripe APIs)."""
    ends = [remote.get("current_period_end"), remote.get("cancel_at")]
    try:
        ends += [item["current_period_end"] for item in remote["items"]["data"]]
    except (KeyError, TypeError):
        pass
    values = [int(v) for v in ends if v]
    if not values:
        return None
    return datetime.fromtimestamp(max(values), timezone.utc).replace(tzinfo=None)


# Stripe never brings a subscription back from these.
ENDED_STATUSES = {"canceled", "incomplete_expired"}


# Stripe statuses that are paid up. ``past_due`` (Stripe is still retrying) only
# keeps access the user already has.
PAID_STATUSES = {"active", "trialing"}


def entitling_subscription(
    subs: list[dict], current_id: str | None, had_access: bool
) -> dict | None:
    """The subscription, of all the customer's, that gives access now; None if none does.

    ``current_id`` is kept unless another is better: paid before past due, then
    renewing before cancellation pending.
    """
    allowed = PAID_STATUSES | ({"past_due"} if had_access else set())
    now = naive_utc_now()
    usable = [
        s
        for s in subs
        if s.get("status") in allowed
        and not (s.get("cancel_at_period_end") and (period_end(s) or now) < now)
    ]
    return max(
        usable,
        key=lambda s: (
            s["status"] in PAID_STATUSES,
            not s.get("cancel_at_period_end"),
            s["id"] == current_id,
            period_end(s) or datetime.min,
        ),
        default=None,
    )


def has_access(row: Subscription) -> bool:
    return row.status == SubscriptionStatus.ACTIVE and row.tier != RevenueTier.AVOD


def is_renewing(remote: Mapping) -> bool:
    return remote.get("status") in CHARGING_STATUSES and not remote.get("cancel_at_period_end")


def _epoch(when: datetime) -> float:
    return when.replace(tzinfo=timezone.utc).timestamp()


def existed_at(remote: Mapping, when: datetime | None) -> bool:
    """Whether the subscription was already there at ``when`` (None: assume so)."""
    return when is None or (remote.get("created") or 0) <= _epoch(when)


# A payment is failing: cancelling ends these at once instead of at the period end.
FAILING_STATUSES = {"past_due", "unpaid"}


async def stop_subscription(remote: Mapping, key: str) -> dict:
    """Do at Stripe what a user's cancel means. Call with no transaction open."""
    if remote.get("status") in FAILING_STATUSES:
        return await asyncio.to_thread(StripeClient.end_subscription, remote["id"])
    return await asyncio.to_thread(StripeClient.set_cancel_at_period_end, remote["id"], True, key)


async def _honour_cancel(
    repo: SubscriptionRepository, subs: list[dict], requested: datetime | None
) -> list[dict]:
    """Stop a subscription that existed when the user cancelled but was not found then."""
    if requested is None:
        return subs
    due = [
        s
        for s in subs
        if (is_renewing(s) or s.get("status") == "unpaid") and existed_at(s, requested)
    ]
    unsent = []
    for remote in due:
        state = await repo.get_stripe_state(remote["id"])
        if state is None or not state.cancel_sent:
            unsent.append(remote)
    await repo.session.commit()
    done: dict[str, dict] = {}
    for remote in unsent:
        logging.getLogger(__name__).error(
            "ALERT %s was still billing after its user cancelled; stopping it", remote["id"]
        )
        key = f"cancel:{remote['id']}:late:{int(time.time() // 60)}"
        done[remote["id"]] = await stop_subscription(remote, key)
    for sub_id in done:
        await repo.mark_cancel_sent(sub_id)
    await repo.session.commit()
    return [done.get(s["id"], s) for s in subs]


def _access(row: Subscription | None) -> tuple | None:
    """Snapshot of the fields that decide access, taken before and after a sync to see a change."""
    if row is None:
        return None
    return (
        row.stripe_subscription_id,
        row.status,
        row.tier,
        row.cancel_at_period_end,
        row.access_ends_at,
        row.legacy_cancel_suspect,
    )


class SyncResult(NamedTuple):
    """What sync_access returns: changed says whether access changed; row is the user's
    subscription row; subs is what Stripe returned; still_billed lists the ids still charging."""

    changed: bool
    row: Subscription | None
    subs: list[dict]
    # Renewing although cancelled here, or although the row gives no access.
    still_billed: list[str] = []


async def sync_access(
    repo: SubscriptionRepository,
    customer_id: str | None,
    *,
    user_id: UUID | None = None,
    subscription_id: str | None = None,
    ended_id: str | None = None,
    more_customers: list[str] | None = None,
) -> SyncResult:
    """Write a user's access from what Stripe says now. The only writer of it from Stripe.

    Webhooks and the reconciler only trigger this. Stripe is read with no
    connection, transaction or lock held: each read takes a ticket first and is
    written only if no later read was, so an older answer never overwrites a
    newer one. Commits what the caller had pending; the caller commits the write.
    ``customer_id`` names the user when it is already stored. ``ended_id`` comes
    from a signed ``deleted`` event, for a subscription Stripe no longer knows.
    """
    # Step 1: find the user, from the customer id when it is not already known. No user, no work.
    if user_id is None and customer_id:
        user_id = await repo.get_customer_owner(customer_id)
    if user_id is None:
        return SyncResult(False, None, [])
    given = [c for c in [customer_id, *(more_customers or [])] if c]
    # Step 2: read Stripe without a lock; write only if no newer read came first. Up to 3 tries.
    for _ in range(3):  # again if our own cancel or resume overtook the read
        ticket = await repo.take_ticket(user_id)
        row = await repo.get_by_user(user_id)
        customers = list(dict.fromkeys([*await repo.get_customer_ids(user_id), *given]))
        own = row.stripe_subscription_id if row else None
        requested = row.cancel_requested_at if row else None
        ids = list(dict.fromkeys(i for i in (own, subscription_id) if i))
        await repo.session.commit()
        subs = await asyncio.to_thread(StripeClient.find_subscriptions, customers, ids)
        subs = await _honour_cancel(repo, subs, requested)

        await repo.lock_user(user_id)
        row = await repo.get_by_user_for_update(user_id)
        if await repo.claim_ticket(user_id, ticket):
            break
        await repo.session.commit()
    else:
        return SyncResult(False, None, [])  # something newer was written each time

    # Step 3: remember the customer ids. Subscriptions Stripe reports as ended are kept in the list,
    # but not as usable ones, and stored ones already marked ended are left out too.
    for found in dict.fromkeys([*given, *(s.get("customer") for s in subs)]):
        if found:
            await repo.add_customer_id(user_id, found)
    usable = []
    for remote in subs:
        if remote.get("status") in ENDED_STATUSES:
            await repo.save_stripe_state(remote["id"], None, True)
            usable.append(remote)
            continue
        state = await repo.get_stripe_state(remote["id"])
        if state is None or state.ended_at is None:
            usable.append(remote)

    # Step 4: update the local row from the subscriptions that are still live.
    before = _access(row)
    if row and row.legacy_cancel_suspect:
        # What was bought after the cancel is not what the user cancelled.
        old = [s for s in subs if existed_at(s, row.cancelled_at)]
        if subs and not any(map(is_renewing, old)):
            row.legacy_cancel_suspect = False
    had = bool(row and (has_access(row) or row.legacy_cancel_suspect))
    best = entitling_subscription(usable, own, had)
    if best is not None:
        if row is None:
            row = await repo.create(user_id, RevenueTier.AVOD, Decimal("0.00"))
        move_row_to(row, best)
    elif row and has_access(row):
        # Only on an answer: about the row's or the event's subscription, about
        # any of them for a row that has none, or a signed "deleted".
        answered = {s["id"] for s in subs}
        if (
            answered & {own, subscription_id}
            or (own is None and subs)
            or (ended_id is not None and own in (None, ended_id))
        ):
            revoke(row)
    await repo.session.flush()

    # Step 5: work out which renewing subscriptions still charge the user without giving access.
    billed = [s for s in subs if is_renewing(s)]
    if row and has_access(row):
        since = row.cancelled_at if row.legacy_cancel_suspect else None
        billed = [s for s in billed if row.legacy_cancel_suspect and existed_at(s, since)]
    return SyncResult(_access(row) != before, row, subs, [s["id"] for s in billed])


def revoke(row: Subscription) -> None:
    """Take access away: cancelled, free tier, price 0, no end date. The caller saves the row."""
    row.status = SubscriptionStatus.CANCELLED
    row.is_active = False
    row.tier = RevenueTier.AVOD
    row.monthly_price = Decimal("0.00")
    row.cancelled_at = naive_utc_now()
    row.cancel_at_period_end = False
    row.access_ends_at = None


def _monthly_price(remote: Mapping) -> Decimal:
    """Monthly price from the first Stripe price on the subscription; SVOD list price if missing."""
    try:
        price = remote["items"]["data"][0]["price"]
        return from_minor_units(int(price["unit_amount"]), str(price["currency"]))
    except (KeyError, IndexError, TypeError, ValueError):  # CurrencyError is a ValueError
        return TIER_PRICES[RevenueTier.SVOD]


def move_row_to(row: Subscription, remote: Mapping) -> None:
    """Point a row at the subscription that gives it access."""
    pending = bool(remote.get("cancel_at_period_end"))
    if not has_access(row):
        row.tier = RevenueTier.SVOD  # the only paid subscription tier
        row.monthly_price = _monthly_price(remote)
    row.stripe_subscription_id = remote["id"]
    row.status = SubscriptionStatus.ACTIVE
    row.is_active = True
    if not row.legacy_cancel_suspect:
        row.cancelled_at = None
    row.cancel_at_period_end = pending
    row.access_ends_at = period_end(remote) if pending else None


def validate_transition(
    current: str | SubscriptionStatus | InvoiceStatus | TrancheStatus,
    target: str | SubscriptionStatus | InvoiceStatus | TrancheStatus,
    allowed: Mapping,
    *,
    context: str = "transition",
) -> None:
    """Raise InvalidStateTransitionError if (current -> target) is not allowed."""
    cur_key = current.value if hasattr(current, "value") else current
    tgt_key = target.value if hasattr(target, "value") else target
    if cur_key not in allowed or tgt_key not in allowed[cur_key]:
        raise InvalidStateTransitionError(
            f"Invalid {context}: {cur_key} -> {tgt_key} not in {list(allowed.keys())}"
        )


# ---------------------------------------------------------------------------
# BillingService
# ---------------------------------------------------------------------------


async def end_for_charge(
    repo: SubscriptionRepository,
    charge_id: str,
    *,
    lost: bool = False,
    refunded_at: int | None = None,
) -> bool:
    """The one rule for money given back, used by webhooks and reconciliation.

    A lost dispute counts, and a full refund made while the period the charge
    paid for was running. While that period still runs, the subscription ends at
    once; afterwards only its renewal stops, so a later paid period is kept (a
    failing one ends at once). Each charge is acted on and recorded once, so a
    later resume stands. The caller commits. True when Stripe was changed.
    """
    claimed = await repo.claim_return(charge_id)
    await repo.session.commit()  # nothing stays open while Stripe is asked
    if not claimed:
        return False
    try:
        changed = await _act_on_return(repo, charge_id, lost, refunded_at)
    except Exception:
        await repo.session.rollback()
        await repo.release_return(charge_id)
        await repo.session.commit()
        raise
    await repo.release_return(charge_id)
    return changed


async def _act_on_return(
    repo: SubscriptionRepository, charge_id: str, lost: bool, refunded_at: int | None
) -> bool:
    # Read back: an event's shape follows the endpoint's API version, this the SDK's.
    charge = await asyncio.to_thread(StripeClient.retrieve_charge, charge_id)
    if not (lost or charge.get("refunded")) or not charge.get("invoice"):
        return False
    sub_id, paid_until = await asyncio.to_thread(
        StripeClient.invoice_subscription, str(charge["invoice"])
    )
    now = time.time()
    if not sub_id or not (lost or paid_until > (refunded_at or now)):
        return False  # refunded after its period was over: nothing changes
    remote = await asyncio.to_thread(StripeClient.retrieve_subscription, sub_id)
    live = remote.get("status") not in ENDED_STATUSES
    action = "already_stopping"
    if live and (paid_until > now or remote.get("status") in FAILING_STATUSES):
        remote = await asyncio.to_thread(StripeClient.end_subscription, sub_id)
        action = "ended"
    elif live and is_renewing(remote):
        remote = await stop_subscription(remote, f"return:{charge_id}:{int(now // 60)}")
        action = "renewal_stopped"
    raw = (remote.get("metadata") or {}).get("user_id")
    try:
        user_id = UUID(str(raw)) if raw else None
    except ValueError:
        user_id = None
    await sync_access(repo, remote.get("customer"), user_id=user_id, subscription_id=sub_id)
    # Same transaction as the row written above.
    repo.record_return(charge_id, sub_id, user_id, action)
    return action != "already_stopping"


class BillingService:
    """Orchestrates all billing-domain operations.

    Depends on repositories (injected) and never accesses the DB session
    directly. Event publishing is delegated to an EventPublisher port so
    the core domain stays free of infrastructure concerns.
    """

    def __init__(
        self,
        sub_repo: SubscriptionRepository,
        purchase_repo: PurchaseRepository,
        inv_repo: InvoiceRepository,
        floor_repo: RegionFloorRepository,
        pool_repo: CreatorPoolRepository,
        milestone_repo: MilestoneRepository,
        payout_repo: PayoutLedgerRepository,
        refund_repo: RefundRepository,
        webhook_events_repo: WebhookEventRepository,
    ):
        """Keep the repositories. Opens no database work and calls no Stripe."""
        self.sub_repo = sub_repo
        self.purchase_repo = purchase_repo
        self.inv_repo = inv_repo
        self.floor_repo = floor_repo
        self.pool_repo = pool_repo
        self.milestone_repo = milestone_repo
        self.payout_repo = payout_repo
        self.refund_repo = refund_repo
        self.webhook_events_repo = webhook_events_repo
        self._logger = logging.getLogger(__name__)

    # -----------------------------------------------------------------------
    # Subscription management
    # -----------------------------------------------------------------------

    async def get_subscription(self, user_id: UUID) -> Subscription | None:
        """Get a user's current subscription tier and details.

        The one entitlement read: a paid period that is over ends here.
        """
        await self.sub_repo.expire_if_over(user_id)
        return await self.sub_repo.get_by_user(user_id)

    async def subscribe(self, user_id: UUID, tier_str: str) -> Subscription:
        """Create or upgrade a subscription to the given tier.

        Validates that the tier is one of AVOD/SVOD/TVOD and applies the
        correct monthly price. TVOD is handled through purchases, not
        subscriptions — but the tier enum is kept for analytics.

        Idempotent: calling with the same tier is a no-op (returns current).
        Reactivates a CANCELLED subscription to ACTIVE on upgrade.
        """
        try:
            tier = RevenueTier(tier_str.lower())
        except ValueError:
            raise TierInvalidError(f"Invalid tier '{tier_str}'. Must be one of: avod, svod, tvod")

        price = TIER_PRICES[tier]
        existing = await self.sub_repo.get_by_user(user_id)
        if existing:
            if existing.tier == tier:
                return existing  # Idempotent no-op.
            # FSM transition on tier change.
            validate_transition(
                existing.status,
                SubscriptionStatus.ACTIVE,
                SUBSCRIPTION_TRANSITIONS,
                context="subscribe",
            )
            existing.tier = tier
            existing.monthly_price = price
            existing.status = SubscriptionStatus.ACTIVE
            existing.is_active = True
            existing.cancelled_at = None
            existing.renewal_date = naive_utc_now()
            await self.sub_repo.session.flush()
            return existing
        return await self.sub_repo.create(user_id, tier, price)

    async def cancel_subscription(self, user_id: UUID) -> Subscription | None:
        """Stop the billing at Stripe at the end of the paid period (#1370).

        Access is untouched here: ``customer.subscription.deleted`` ends it.
        Every live subscription of the user is cancelled. Nothing is recorded
        unless Stripe accepted all of them; otherwise ``CancellationFailed``.
        Returns the row (``cancel_at_period_end`` False when there was nothing to
        cancel, as for a user who never paid), or None without a row.
        """
        # Step 1: read the stored row, the Stripe customers, and (for an old payer) the invoices.
        sub = await self.sub_repo.get_by_user(user_id)
        customers = await self.sub_repo.get_customer_ids(user_id)
        paid = bool(sub and has_access(sub))
        stored_id = sub.stripe_subscription_id if sub else None
        version = sub.updated_at.isoformat() if sub and sub.updated_at else ""
        # Every checkout since customers are stored reuses one. Only a payer from
        # before has to be found through the invoices.
        invoice_ids = [] if customers else await self.inv_repo.stripe_invoice_ids(user_id)
        if not sub and not customers and not invoice_ids:
            return None
        requested = naive_utc_now()
        # No transaction stays open across the Stripe calls below.
        await self.sub_repo.session.commit()
        # Step 2: stop each live subscription at Stripe. A Stripe error stops here.
        try:
            for invoice_id in invoice_ids:
                customer = await asyncio.to_thread(StripeClient.invoice_customer, invoice_id)
                if customer and customer not in customers:
                    customers.append(customer)
                    await self.sub_repo.add_customer_id(user_id, customer)
                    await self.sub_repo.session.commit()
            live = await self._live_subscriptions(customers, [stored_id])
            ends: dict[str, datetime | None] = {}
            stopped: list[str] = []
            for remote in live:
                if remote.get("status") in FAILING_STATUSES or not remote.get(
                    "cancel_at_period_end"
                ):
                    # Same key for a retry of this attempt, a new one after a
                    # resume (row changed) or a minute later (Stripe caches errors).
                    key = f"cancel:{remote['id']}:{version}:{int(time.time() // 60)}"
                    remote = await stop_subscription(remote, key)
                stopped.append(remote["id"])
                if remote.get("status") not in ENDED_STATUSES:
                    ends[remote["id"]] = period_end(remote)
        except StripeError as exc:
            raise self._cancellation_failed(user_id, "stripe_error", str(exc)) from exc
        # Step 3: nothing stopped but still paid? Re-check; an earlier try may have ended it.
        if not stopped and paid:
            # An earlier attempt may have ended it at once and lost the answer.
            synced = await sync_access(
                self.sub_repo, None, user_id=user_id, more_customers=customers
            )
            await self.sub_repo.session.commit()
            paid = bool(synced.row and has_access(synced.row))
        if not stopped and paid:
            raise self._cancellation_failed(
                user_id, "subscription_not_found", "paid user with no Stripe subscription"
            )
        if not sub:
            # Paid, and the webhook is late: make the row first.
            await sync_access(self.sub_repo, None, user_id=user_id, more_customers=customers)
            await self.sub_repo.session.commit()

        # Step 4: record the cancel on the row and the Stripe results, then save.
        sub = await self.sub_repo.get_by_user_for_update(user_id)
        if not sub:
            return None
        sub.cancel_requested_at = requested
        for sub_id in stopped:
            await self.sub_repo.mark_cancel_sent(sub_id)
        if ends:
            # The one that runs longest decides when access ends.
            last = max(ends, key=lambda i: ends[i] or datetime.min)
            sub.stripe_subscription_id = last
            sub.cancel_at_period_end = True
            sub.access_ends_at = ends[last]
        elif stopped:
            revoke(sub)  # ended at once: a payment was failing
        await self.sub_repo.invalidate_reads(user_id)
        await self.sub_repo.session.flush()
        return sub

    async def _live_subscriptions(
        self, customer_ids: list[str], subscription_ids: list[str | None]
    ) -> list[dict]:
        """Subscriptions that can still charge."""
        found = await asyncio.to_thread(
            StripeClient.find_subscriptions, customer_ids, [i for i in subscription_ids if i]
        )
        return [s for s in found if s.get("status") not in ENDED_STATUSES]

    async def start_checkout(self, user_id: UUID, tier: str) -> str:
        """URL of the one Checkout Session this user may pay.

        Refuses (``AlreadySubscribed``) while Stripe holds a charging
        subscription. Concurrent calls share an idempotency key, later ones reuse
        the open session, so a second payment cannot be opened. The Stripe
        customer is created and stored first, so whatever is bought can be listed.
        """
        # Step 1: read the stored subscription and any open checkout session.
        sub = await self.sub_repo.get_by_user(user_id)
        stored_id = sub.stripe_subscription_id if sub else None
        customers = await self.sub_repo.get_customer_ids(user_id)
        session_id, generation = await self.sub_repo.get_pending_checkout(user_id)
        await self.sub_repo.session.commit()

        # Step 2: refuse if Stripe already holds a subscription that charges this user.
        live = await self._live_subscriptions(customers, [stored_id])
        if any(s.get("status") in CHARGING_STATUSES for s in live):
            raise AlreadySubscribed("You already have a subscription.")
        # Step 3: reuse an open checkout session. If it was paid, wait for the webhook.
        if session_id:
            previous = await asyncio.to_thread(StripeClient.retrieve_checkout_session, session_id)
            if previous.get("status") == "open":
                return str(previous["url"])
            paid_for = previous.get("subscription")
            if previous.get("status") == "complete" and paid_for:
                remote = await asyncio.to_thread(StripeClient.retrieve_subscription, paid_for)
                if remote.get("status") in CHARGING_STATUSES:
                    # Paid, webhook not processed yet.
                    raise AlreadySubscribed("Your payment is being processed.")
            generation += 1
        # Step 4: reuse a Stripe customer that still exists, or create one and store its id.
        customer_id = None
        gone = ""
        for known in customers:
            if await asyncio.to_thread(StripeClient.customer_exists, known):
                customer_id = known
                break
            gone = f":after:{known}"
        if customer_id is None:
            customer_id = await asyncio.to_thread(StripeClient.create_customer, user_id, gone)
            await self.sub_repo.add_customer_id(user_id, customer_id)
            await self.sub_repo.session.commit()
        # Step 5: create the checkout session; the idempotency key makes a retry get the same one.
        try:
            session = await asyncio.to_thread(
                StripeClient.create_checkout_session,
                user_id=user_id,
                price_id=settings.STRIPE_SVOD_PRICE_ID,
                tier=tier,
                success_url=settings.STRIPE_SUCCESS_URL,
                cancel_url=settings.STRIPE_CANCEL_URL,
                idempotency_key=f"checkout:{user_id}:{tier}:{generation}",
                customer_id=customer_id,
            )
        except StripeError as exc:
            if isinstance(exc.__cause__, stripe.APIError):
                # Stripe replays a 5xx for the same key for a day. A timeout keeps
                # the key: the session may exist and must be the one returned.
                await self.sub_repo.save_pending_checkout(user_id, None, generation + 1)
                await self.sub_repo.session.commit()
            raise
        # Step 6: remember the session, so a repeated call reuses it, and return its payment link.
        await self.sub_repo.save_pending_checkout(user_id, session.id, generation)
        return str(session.url)

    async def alert_duplicate_subscriptions(
        self, user_id: UUID, customer_id: str | None, subscription_ids: list[str | None]
    ) -> None:
        """Two charging subscriptions for one user: say so loudly; never auto-refund.

        Call before writing anything: it talks to Stripe.
        """
        customers = await self.sub_repo.get_customer_ids(user_id)
        if customer_id and customer_id not in customers:
            customers.append(customer_id)
        # Nothing is written yet: hold no transaction across the Stripe calls.
        await self.sub_repo.session.commit()
        try:
            live = await self._live_subscriptions(customers, subscription_ids)
        except StripeError as exc:
            self._logger.error("Duplicate subscription check failed for %s: %s", user_id, exc)
            return
        charging = sorted(s["id"] for s in live if s.get("status") in CHARGING_STATUSES)
        if len(charging) > 1:
            DUPLICATE_SUBSCRIPTIONS.inc()
            self._logger.error(
                "ALERT user %s is charged by %d subscriptions: %s",
                user_id,
                len(charging),
                charging,
            )

    async def resume_subscription(self, user_id: UUID) -> Subscription | None:
        """Undo a pending cancellation. None if there is nothing to resume."""
        sub = await self.sub_repo.get_by_user(user_id)
        if (
            not sub
            or sub.status != SubscriptionStatus.ACTIVE
            or not sub.cancel_at_period_end
            or not sub.stripe_subscription_id
        ):
            return None
        current = sub.stripe_subscription_id
        version = sub.updated_at.isoformat() if sub.updated_at else ""
        await self.sub_repo.session.commit()
        remote = await asyncio.to_thread(StripeClient.retrieve_subscription, current)
        if remote.get("status") not in {"active", "trialing"}:
            return None
        key = f"resume:{current}:{version}"
        key = f"{key}:{int(time.time() // 60)}"
        await asyncio.to_thread(StripeClient.set_cancel_at_period_end, current, False, key)
        sub = await self.sub_repo.get_by_user_for_update(user_id)
        if not sub:
            return None
        sub.cancel_at_period_end = False
        sub.access_ends_at = None
        sub.cancel_requested_at = None
        await self.sub_repo.invalidate_reads(user_id)
        await self.sub_repo.session.flush()
        return sub

    def _cancellation_failed(self, user_id: UUID, reason: str, detail: str) -> CancellationFailed:
        """Count and log a failed cancellation as an ALERT, then return the error for the user."""
        CANCELLATION_FAILURES.labels(reason=reason).inc()
        self._logger.error(
            "ALERT cancellation failed for user %s (%s): %s. The user may still be charged.",
            user_id,
            reason,
            detail,
        )
        return CancellationFailed("Your subscription was NOT cancelled. Please try again.")

    # -----------------------------------------------------------------------
    # TVOD purchases
    # -----------------------------------------------------------------------

    async def get_purchase_price(self, content_id: UUID) -> Decimal:
        """Canonical server-side price for a title.

        content-service is the single source of truth for TVOD pricing; the
        client never supplies an amount. Used by the checkout route so the
        Stripe session is priced from the same value the purchase records.
        """
        return await self._fetch_content_price(content_id)

    async def _fetch_content_details(self, content_id: UUID) -> tuple[Decimal, UUID]:
        """Ask content-service for a title's TVOD price and creator.

        Raises ValueError if the title is missing, has no price or creator, or the call fails.
        Any title is priced, whatever the buyer's country.
        """
        content_service_url = "http://content-service:8000"
        # Any title can be priced, whatever the buyer's country.
        async with httpx.AsyncClient(timeout=5.0, headers={"X-Viewer-Country": "*"}) as client:
            try:
                response = await client.get(f"{content_service_url}/api/v1/content/{content_id}")
                response.raise_for_status()
                data = response.json()
                price = data.get("price_usd")
                if price is None:
                    raise ValueError(f"Content {content_id} does not have a TVOD price set")
                creator_raw = data.get("creator_id") or data.get("creatorId") or data.get("creator")
                if not creator_raw:
                    raise ValueError(f"Content {content_id} has no creator_id")
                try:
                    creator_id = UUID(str(creator_raw))
                except ValueError:
                    raise ValueError(f"Invalid creator_id for content {content_id}")
                return Decimal(str(price)), creator_id
            except httpx.HTTPStatusError as e:
                if e.response.status_code == 404:
                    raise ValueError(f"Content {content_id} not found")
                raise ValueError(f"Failed to fetch content details: {e}")
            except Exception as e:
                if isinstance(e, ValueError):
                    raise
                raise ValueError(f"Failed to fetch content details: {e}")

    async def _fetch_content_price(self, content_id: UUID) -> Decimal:
        price, _ = await self._fetch_content_details(content_id)
        return price

    async def purchase_title(
        self,
        user_id: UUID,
        content_id: UUID,
        currency: str = "USD",
        stripe_payment_intent_id: str | None = None,
    ) -> Purchase:
        """Record a one-off TVOD purchase (pay-per-view).

        Uses a deterministic idempotency key derived from user+content
        so duplicate requests are safe. Currency validated against ISO-4217.
        Price is fetched from the content service (canonical source).
        """
        validate_currency(currency)

        # Fetch canonical price from content service
        price = await self._fetch_content_price(content_id)

        idem_key = f"tvod:{user_id}:{content_id}"
        existing = await self.purchase_repo.get_by_user_and_content(user_id, content_id)
        if existing:
            return existing

        purchase = await self.purchase_repo.create(
            user_id=user_id,
            content_id=content_id,
            price=price,
            idempotency_key=idem_key,
            currency=currency,
            stripe_payment_intent_id=stripe_payment_intent_id,
        )
        # Also create an invoice for the purchase.
        await self.inv_repo.create(
            user_id=user_id,
            amount=price,
            currency=currency,
            purchase_id=purchase.id,
        )
        return purchase

    # -----------------------------------------------------------------------
    # Stripe webhooks
    # -----------------------------------------------------------------------

    async def record_subscription_ended(self, stripe_subscription_id: str, event_ts: int) -> None:
        await self.sub_repo.lock_stripe_subscription(stripe_subscription_id)
        await self.sub_repo.save_stripe_state(stripe_subscription_id, event_ts, True)

    async def process_refund(
        self,
        refund_id: str,
        charge_id: str,
        amount: Decimal,
        currency: str,
        *,
        invoice_id: UUID | None = None,
        user_id: UUID | None = None,
        reason: str | None = None,
        payment_intent_id: str | None = None,
        stripe_invoice_id: str | None = None,
    ) -> Refund:
        """Record one refund against the right invoice, exactly once. Stripe is the authority for
        the amount. A refund that cannot be matched to an invoice, or does not match it, is kept as
        PENDING_REVIEW and not applied. Returns the stored refund row."""
        validate_currency(currency)
        # Step 1: a refund already stored is returned unchanged.
        existing = await self.refund_repo.get_by_refund_id(refund_id)
        if existing:
            return existing
        # Step 2: ask Stripe for the refund and its charge.
        # Stripe is asked before the lock, with no transaction open.
        await self.commit()
        try:
            stripe_refund = await asyncio.to_thread(StripeClient.retrieve_refund, refund_id)
        except Exception:
            stripe_refund = None
        looked_up_charge = (stripe_refund or {}).get("charge") or charge_id
        charge_obj = None
        if looked_up_charge:
            try:
                charge_obj = await asyncio.to_thread(
                    StripeClient.retrieve_charge, str(looked_up_charge)
                )
            except Exception:
                charge_obj = None
        # Step 3: lock this refund id so a duplicate delivery waits, then check again.
        # Held until this transaction ends, so a concurrent delivery of the same
        # refund waits here and then sees the committed row below instead of
        # applying the refund to the invoice a second time.
        await self.refund_repo.lock_refund_id(refund_id)
        existing = await self.refund_repo.get_by_refund_id(refund_id)
        if existing:
            return existing
        # Step 4: take amount and currency from Stripe if it has them; a mismatch goes to review.
        authoritative_amount = None
        authoritative_currency = None
        authoritative_charge = charge_id or None
        authoritative_pi = payment_intent_id
        authoritative_stripe_invoice = stripe_invoice_id
        try:
            if stripe_refund:
                amt = stripe_refund.get("amount")
                cur = stripe_refund.get("currency")
                if amt is not None and cur:
                    acur = str(cur).upper()
                    try:
                        validate_currency(acur)
                        authoritative_currency = acur
                        authoritative_amount = from_minor_units(int(amt), acur)
                    except Exception:
                        pass
                if stripe_refund.get("charge"):
                    authoritative_charge = str(stripe_refund.get("charge"))
                if stripe_refund.get("payment_intent"):
                    authoritative_pi = str(stripe_refund.get("payment_intent"))
                if authoritative_amount is not None and authoritative_currency is not None:
                    if authoritative_amount != amount or authoritative_currency != currency.upper():
                        self._logger.warning(
                            "Refund %s amount mismatch webhook %s %s vs stripe %s %s",
                            refund_id,
                            amount,
                            currency,
                            authoritative_amount,
                            authoritative_currency,
                        )
                        refund = await self.refund_repo.create(
                            refund_id=refund_id,
                            charge_id=authoritative_charge or charge_id,
                            amount=amount,
                            currency=currency,
                            invoice_id=None,
                            user_id=user_id,
                            reason=reason,
                            status=RefundStatus.PENDING_REVIEW,
                        )
                        return refund
                    amount = authoritative_amount
                    currency = authoritative_currency
        except Exception:
            pass
        # Step 5: find the invoice by Stripe invoice id, then payment intent, then charge.
        resolved_invoice = None
        resolved_invoice_id = None
        if resolved_invoice_id is None:
            if authoritative_stripe_invoice:
                try:
                    inv = await self.inv_repo.get_by_stripe_invoice_id(authoritative_stripe_invoice)
                    if inv:
                        resolved_invoice = inv
                        resolved_invoice_id = inv.id
                except Exception:
                    pass
            if resolved_invoice_id is None and authoritative_pi:
                try:
                    pur = await self.purchase_repo.get_by_stripe_payment_intent_id(authoritative_pi)
                    if pur:
                        inv = await self.inv_repo.get_by_purchase_id(pur.id)
                        if inv:
                            resolved_invoice = inv
                            resolved_invoice_id = inv.id
                except Exception:
                    pass
            if resolved_invoice_id is None and authoritative_charge:
                try:
                    if charge_obj:
                        ci = charge_obj.get("invoice")
                        cpi = charge_obj.get("payment_intent")
                        if ci and resolved_invoice_id is None:
                            try:
                                inv = await self.inv_repo.get_by_stripe_invoice_id(str(ci))
                                if inv:
                                    resolved_invoice = inv
                                    resolved_invoice_id = inv.id
                            except Exception:
                                pass
                            if ci:
                                authoritative_stripe_invoice = str(ci)
                        if cpi:
                            authoritative_pi = str(cpi)
                            if resolved_invoice_id is None:
                                try:
                                    pur = await self.purchase_repo.get_by_stripe_payment_intent_id(
                                        str(cpi)
                                    )
                                    if pur:
                                        inv = await self.inv_repo.get_by_purchase_id(pur.id)
                                        if inv:
                                            resolved_invoice = inv
                                            resolved_invoice_id = inv.id
                                except Exception:
                                    pass
                except Exception:
                    pass
            if resolved_invoice_id is None and authoritative_pi:
                try:
                    pur = await self.purchase_repo.get_by_stripe_payment_intent_id(authoritative_pi)
                    if pur:
                        inv = await self.inv_repo.get_by_purchase_id(pur.id)
                        if inv:
                            resolved_invoice = inv
                            resolved_invoice_id = inv.id
                except Exception:
                    pass
        # Step 6: if Stripe found no invoice, use the invoice the caller gave, if any.
        if resolved_invoice_id is None and invoice_id is not None:
            # Stripe linkage unavailable (a routine Stripe degradation) — fall
            # back to the caller-supplied local invoice rather than stranding a
            # settled refund in PENDING_REVIEW with no invoice to apply against.
            resolved_invoice = await self.inv_repo.get(invoice_id)
            if resolved_invoice is not None:
                resolved_invoice_id = resolved_invoice.id
        # Step 7: no invoice matches, or the invoice or currency differs: keep it for review.
        if resolved_invoice is None:
            refund = await self.refund_repo.create(
                refund_id=refund_id,
                charge_id=authoritative_charge or charge_id,
                amount=amount,
                currency=currency,
                invoice_id=None,
                user_id=user_id,
                reason=reason,
                status=RefundStatus.PENDING_REVIEW,
            )
            self._logger.warning(
                "Refund %s pending review: unresolved invoice charge=%s pi=%s",
                refund_id,
                authoritative_charge,
                authoritative_pi,
            )
            return refund
        if invoice_id is not None and invoice_id != resolved_invoice_id:
            refund = await self.refund_repo.create(
                refund_id=refund_id,
                charge_id=authoritative_charge or charge_id,
                amount=amount,
                currency=currency,
                invoice_id=None,
                user_id=user_id,
                reason=reason,
                status=RefundStatus.PENDING_REVIEW,
            )
            self._logger.warning(
                "Refund %s pending review: supplied invoice %s does not match"
                " Stripe-linked invoice %s",
                refund_id,
                invoice_id,
                resolved_invoice_id,
            )
            return refund
        if resolved_invoice.currency.upper() != currency.upper():
            refund = await self.refund_repo.create(
                refund_id=refund_id,
                charge_id=authoritative_charge or charge_id,
                amount=amount,
                currency=currency,
                invoice_id=resolved_invoice_id,
                user_id=user_id,
                reason=reason,
                status=RefundStatus.PENDING_REVIEW,
            )
            self._logger.warning(
                "Refund %s pending review: currency mismatch invoice=%s refund=%s",
                refund_id,
                resolved_invoice.currency,
                currency,
            )
            return refund
        # ``resolved_invoice`` is non-None from the guard above, and every branch
        # that sets it also sets ``resolved_invoice_id`` to its id. Reading the id
        # off the invoice keeps the two from drifting apart and needs no extra
        # narrowing of the parallel optional.
        # Step 8: apply the refund to the invoice; reject it if it exceeds the invoice amount.
        applied = await self.refund_repo.apply_to_invoice(resolved_invoice.id, amount)
        status = RefundStatus.PROCESSED if applied else RefundStatus.REJECTED
        if status == RefundStatus.REJECTED:
            self._logger.warning(
                "Refund %s rejected: would exceed invoice %s amount %s",
                refund_id,
                resolved_invoice_id,
                amount,
            )
        refund = await self.refund_repo.create(
            refund_id=refund_id,
            charge_id=authoritative_charge or charge_id,
            amount=amount,
            currency=currency,
            invoice_id=resolved_invoice_id,
            user_id=user_id,
            reason=reason,
            status=status,
        )
        return refund

    # -----------------------------------------------------------------------
    # Sustenance Engine — Floor
    # -----------------------------------------------------------------------

    async def get_floor(self, region_code: str):
        """Fetch the living-wage floor for a region (admin-editable)."""
        return await self.floor_repo.get_by_region(region_code)

    async def list_floors(self):
        """List all regional floor configurations."""
        return await self.floor_repo.list_all()

    # -----------------------------------------------------------------------
    # Sustenance Engine — Creator Pool
    # -----------------------------------------------------------------------

    async def get_pool_status(self):
        """Get the latest Creator Pool entry (balance / redistribution status)."""
        return await self.pool_repo.get_latest()

    async def accrue_pool(
        self,
        cycle_start: datetime,
        cycle_end: datetime,
        net_revenue: Decimal,
    ) -> CreatorPoolEntry:
        """Accrue a Creator Pool entry for a payout cycle.

        15% of net revenue flows into the pool. Actual redistribution to
        below-floor creators happens in the creators-service; this method
        just records the pool contribution.
        """
        pool_pct = CREATOR_POOL_PERCENTAGE
        entry = await self.pool_repo.create_entry(
            cycle_start,
            cycle_end,
            net_revenue,
            pool_pct,
        )
        return entry

    # -----------------------------------------------------------------------
    # Sustenance Engine — Milestone-Tranched Funding
    # -----------------------------------------------------------------------

    async def create_milestone(
        self,
        creator_id: UUID,
        project_title: str,
        total_commitment: Decimal,
        caller_id: UUID | None = None,
        caller_is_admin: bool = False,
    ) -> Milestone:
        """Create a milestone commitment with 4 tranches (10/20/30/40%).

        All tranches start as LOCKED. They are released one at a time as
        milestones are verified.
        """
        if caller_id is None:
            raise MilestoneAuthorizationError("caller identity required")
        if caller_id != creator_id and not caller_is_admin:
            raise MilestoneAuthorizationError(
                "not authorized to create milestone for another creator"
            )
        return await self.milestone_repo.create(creator_id, project_title, total_commitment)

    async def release_tranche(
        self,
        milestone_id: UUID,
        tranche_number: int,
        caller_id: UUID | None = None,
        caller_is_admin: bool = False,
    ) -> MilestoneTranche:
        """Release a specific tranche after its milestone has been verified.

        Tranche must be in LOCKED status and the milestone must not be
        KILLED. On release, a corresponding payout accrual is created.
        """
        if caller_id is None or not caller_is_admin:
            raise MilestoneAuthorizationError("admin privileges required")
        # Lock the parent row before checking any status (#1142): a concurrent
        # kill_milestone must either finish first (and be seen here) or wait.
        milestone = await self.milestone_repo.get_for_update(milestone_id)
        if not milestone:
            raise BillingError(f"Milestone {milestone_id} not found")
        if milestone.status == MilestoneStatus.KILLED:
            raise MilestoneKillError("Cannot release tranches on a killed milestone")

        tranches = await self.milestone_repo.get_tranches_for_update(milestone_id)
        tranche = next((t for t in tranches if t.tranche_number == tranche_number), None)
        if not tranche:
            raise BillingError(f"Tranche {tranche_number} not found for milestone {milestone_id}")

        validate_transition(
            tranche.status, TrancheStatus.RELEASED, TRANCHE_TRANSITIONS, context="release_tranche"
        )
        tranche.status = TrancheStatus.RELEASED
        tranche.released_at = naive_utc_now()

        idem_key = f"tranche:{milestone_id}:{tranche_number}"
        validate_currency("USD")
        await self.payout_repo.accrue(
            creator_id=milestone.creator_id,
            amount=tranche.amount,
            currency="USD",
            idempotency_key=idem_key,
            cycle_start=milestone.created_at,
            cycle_end=naive_utc_now(),
            breakdown={"type": "milestone_tranche", "tranche_number": tranche_number},
        )
        return tranche

    async def kill_milestone(
        self,
        milestone_id: UUID,
        caller_id: UUID | None = None,
        caller_is_admin: bool = False,
    ) -> Milestone:
        """Kill a milestone: revert all unreleased tranches to the Creator Pool.

        Already-released tranches are NOT clawed back — only LOCKED ones
        revert. The reverted funds become available for redistribution in
        the next pool cycle.
        """
        if caller_id is None or not caller_is_admin:
            raise MilestoneAuthorizationError("admin privileges required")
        milestone = await self.milestone_repo.get_for_update(milestone_id)
        if not milestone:
            raise BillingError(f"Milestone {milestone_id} not found")

        milestone.status = MilestoneStatus.KILLED

        tranches = await self.milestone_repo.get_tranches_for_update(milestone_id)
        now = naive_utc_now()
        for tranche in tranches:
            if tranche.status == TrancheStatus.LOCKED:
                tranche.status = TrancheStatus.REVERTED
                tranche.reverted_at = now

        return milestone

    # -----------------------------------------------------------------------
    # Payout Ledger
    # -----------------------------------------------------------------------

    async def get_payout_history(self, creator_id: UUID):
        """Get all payout ledger entries for a creator."""
        return await self.payout_repo.get_by_creator(creator_id)

    async def accrue_payout(
        self,
        creator_id: UUID,
        amount: Decimal,
        currency: str,
        idempotency_key: str,
        cycle_start: datetime,
        cycle_end: datetime,
        breakdown: dict | None = None,
    ) -> PayoutLedger:
        """Accrue a creator payout, idempotently.

        If a payout with the same idempotency_key already exists with
        the same amount, the existing entry is returned (safe retry).
        If it exists with a DIFFERENT amount, that's a conflict.
        Currency validated against ISO-4217 allowlist.
        """
        validate_currency(currency)
        existing = await self.payout_repo.get_by_idempotency_key(idempotency_key)
        if existing:
            if existing.amount != amount:
                raise DuplicatePayoutError(
                    f"Payout {idempotency_key} already exists with amount "
                    f"{existing.amount}, cannot re-accrue as {amount}"
                )
            return existing  # Idempotent retry — safe.

        return await self.payout_repo.accrue(
            creator_id=creator_id,
            amount=amount,
            currency=currency,
            idempotency_key=idempotency_key,
            cycle_start=cycle_start,
            cycle_end=cycle_end,
            breakdown=breakdown,
        )

    # -----------------------------------------------------------------------
    # Transaction management (single commit per operation, #211)
    # -----------------------------------------------------------------------

    async def commit(self) -> None:
        """Commit the current transaction."""
        await self.webhook_events_repo.session.commit()

    async def rollback(self) -> None:
        """Rollback the current transaction."""
        await self.webhook_events_repo.session.rollback()

    # -----------------------------------------------------------------------
    # Creator share calculation
    # -----------------------------------------------------------------------

    @staticmethod
    def calculate_creator_share(svod_revenue: Decimal) -> Decimal:
        """Calculate the minimum creator share from SVOD revenue.

        The >=55% creator share is a contractual floor, not a cap.
        This method computes the floor; actual payouts may be higher
        when the Creator Pool top-up is applied.
        """
        return svod_revenue * CREATOR_SHARE_PERCENTAGE
