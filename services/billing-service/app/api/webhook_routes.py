"""Receives and applies the Stripe webhook events of the billing service."""

from typing import Annotated, Any

"""Stripe webhook handler for the billing service.

Receives events from Stripe, verifies their signature, and dispatches
to the appropriate handler. All processing is idempotent -- we use
the Stripe event ID as the idempotency key backed by the durable
stripe_webhook_events table (#47). Replayed webhooks race on the
unique event_id constraint; exactly one wins and processes.

Handled events:
  - checkout.session.completed  -> activate SVOD sub or record TVOD purchase
  - customer.subscription.updated -> read Stripe, write access (sync_access)
  - customer.subscription.deleted -> cancel sub (revert to AVOD)
  - invoice.paid                -> record invoice payment (PENDING/FAILED->PAID)
  - payment_intent.succeeded    -> trigger payout ledger accrual
  - charge.refunded / refund.created -> process refund idempotently
  - charge.dispute.closed       -> a lost dispute ends or stops its subscription
"""

import asyncio
import logging
from decimal import Decimal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.datetime_utils import naive_utc_now
from app.core.money import CurrencyError, from_minor_units, to_minor_units, validate_currency
from app.core.settings import settings
from app.core.stripe_client import StripeClient, StripeError
from app.models import (
    InvoiceStatus,
    RevenueTier,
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
from app.services import BillingError, BillingService, end_for_charge, sync_access

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/billing", tags=["billing", "webhooks"])


# ---------------------------------------------------------------------------
# DI helpers
# ---------------------------------------------------------------------------


async def get_billing_service(db: Annotated[AsyncSession, Depends(get_db)]) -> BillingService:
    """Wire up BillingService with all its repositories."""
    return BillingService(
        sub_repo=SubscriptionRepository(db),
        purchase_repo=PurchaseRepository(db),
        inv_repo=InvoiceRepository(db),
        floor_repo=RegionFloorRepository(db),
        pool_repo=CreatorPoolRepository(db),
        milestone_repo=MilestoneRepository(db),
        payout_repo=PayoutLedgerRepository(db),
        refund_repo=RefundRepository(db),
        webhook_events_repo=WebhookEventRepository(db),
    )


# ---------------------------------------------------------------------------
# Event handlers (all async; called after durable claim + commit)
# ---------------------------------------------------------------------------


async def _handle_checkout_session_completed(
    event: dict[str, Any],
    service: BillingService,
) -> None:
    """Handle a finished Stripe Checkout session.

    A subscription (SVOD) session grants access through sync_access, after a duplicate check.
    A title (TVOD) session records the purchase only if it was paid and the amount and currency
    match the server price. Otherwise it raises, so the event is marked failed and Stripe retries.
    """
    # Step 1: find the session, its metadata and the user it belongs to.
    session = event["data"]["object"]
    metadata = session.get("metadata", {})
    user_id_str = metadata.get("user_id") or session.get("client_reference_id")
    if not user_id_str:
        logger.warning("checkout.session.completed has no user_id: %s", session.get("id"))
        return

    user_id = UUID(user_id_str)
    tier = metadata.get("tier")
    # Subscription branch: refuse a second live subscription, then record access from Stripe.
    if tier:
        try:
            tier_enum = RevenueTier(tier.lower())
        except ValueError:
            logger.warning("Unknown tier '%s' in checkout.session.completed", tier)
            return

        if tier_enum == RevenueTier.AVOD:
            return
        stripe_sub_id = session.get("subscription")
        if not isinstance(stripe_sub_id, str) or not stripe_sub_id:
            logger.warning(
                "Refusing to grant %s to user %s: session %s has no subscription",
                tier,
                user_id,
                session.get("id"),
            )
            return
        customer_id = session.get("customer")
        if not isinstance(customer_id, str):
            customer_id = None
        previous = await service.sub_repo.get_by_user(user_id)
        await service.alert_duplicate_subscriptions(
            user_id,
            customer_id,
            [previous.stripe_subscription_id if previous else None, stripe_sub_id],
        )
        await sync_access(
            service.sub_repo, customer_id, user_id=user_id, subscription_id=stripe_sub_id
        )

    elif metadata.get("type") == "tvod":
        content_id_str = metadata.get("content_id")
        if not content_id_str:
            logger.warning("TVOD checkout missing content_id: %s", session.get("id"))
            return

        # Title branch: check payment, currency and amount against the server price, then record it.
        content_id = UUID(content_id_str)
        payment_status = session.get("payment_status")
        if payment_status != "paid":
            raise BillingError(f"Checkout session not paid: {payment_status}")
        currency = session.get("currency", "USD").upper()
        try:
            validate_currency(currency)
        except CurrencyError as exc:
            raise BillingError(str(exc)) from exc
        if currency != settings.DEFAULT_CURRENCY:
            raise BillingError(
                f"Currency mismatch: expected {settings.DEFAULT_CURRENCY} got {currency}"
            )
        amount_total = session.get("amount_total")
        if amount_total is None:
            raise BillingError("Missing amount_total in checkout session")
        try:
            canonical_price = await service._fetch_content_price(content_id)
        except ValueError as exc:
            raise BillingError(str(exc)) from exc
        expected_minor = to_minor_units(canonical_price, currency)
        if int(amount_total) != expected_minor:
            raise BillingError(
                f"Amount mismatch: expected {expected_minor} got {amount_total} for content {content_id}"
            )
        stripe_payment_intent_id = session.get("payment_intent")
        await service.purchase_title(
            user_id,
            content_id,
            currency=currency,
            stripe_payment_intent_id=stripe_payment_intent_id,
        )
        logger.info(
            "TVOD purchase recorded for user %s (content=%s, amount=%s)",
            user_id,
            content_id,
            canonical_price,
        )


async def _resolve_subscription_user(
    sub_obj: dict[str, Any], service: BillingService
) -> UUID | None:
    """The local user a Stripe subscription belongs to.

    1. ``metadata.user_id`` (set by checkout since ``subscription_data``).
    2. The stored ``stripe_subscription_id`` (set when checkout completed).
    3. Subscriptions created before either existed: the Checkout Session that
       created them still carries our ``client_reference_id``.
    """
    stripe_sub_id = sub_obj.get("id")
    raw = (sub_obj.get("metadata") or {}).get("user_id")
    if not raw and stripe_sub_id:
        stored = await service.sub_repo.get_by_stripe_subscription_id(stripe_sub_id)
        if stored is not None:
            return stored.user_id
        await service.commit()  # nothing stays open while Stripe is asked
        checkout = await asyncio.to_thread(
            StripeClient.find_checkout_session_for_subscription, stripe_sub_id
        )
        raw = (checkout or {}).get("client_reference_id") or (
            ((checkout or {}).get("metadata") or {}).get("user_id")
        )
    if not raw:
        logger.warning("Subscription event %s has no resolvable user", stripe_sub_id)
        return None
    try:
        return UUID(str(raw))
    except ValueError:
        logger.warning("Subscription event %s has an invalid user id", stripe_sub_id)
        return None


async def _sync_from_event(
    sub_obj: dict[str, Any], service: BillingService, ended_id: str | None = None
) -> UUID | None:
    """A subscription event only says whom to ask Stripe about, never what is true."""
    user_id = await _resolve_subscription_user(sub_obj, service)
    if user_id is not None:
        customer = sub_obj.get("customer")
        await sync_access(
            service.sub_repo,
            customer if isinstance(customer, str) else None,
            user_id=user_id,
            subscription_id=sub_obj.get("id"),
            ended_id=ended_id,
        )
    return user_id


async def _handle_subscription_updated(
    event: dict[str, Any],
    service: BillingService,
) -> None:
    await _sync_from_event(event["data"]["object"], service)


async def _handle_subscription_deleted(
    event: dict[str, Any],
    service: BillingService,
) -> None:
    """Handle a deleted subscription: re-read it from Stripe, and remember it if no user is
    found."""
    sub_obj = event["data"]["object"]
    if await _sync_from_event(sub_obj, service, sub_obj.get("id")) is None and sub_obj.get("id"):
        # Nobody to sync yet: remember it, so it is never granted.
        await service.record_subscription_ended(sub_obj["id"], event.get("created", 0))


def _invoice_amount_major_units(invoice_obj: dict[str, Any]) -> tuple[Decimal, str] | None:
    """Convert a Stripe invoice ``total`` into exact major units.

    Stripe reports ``total`` in the currency's *minor units*, and how many
    minor units a currency has is a property of the currency itself (JPY 0,
    USD 2, BHD 3). Dividing by a hardcoded 100 misstates every invoice in a
    currency that is not 2-decimal by 100x or 1000x, so the divisor comes
    from the ISO-4217 table in :mod:`app.core.money` via
    :func:`from_minor_units`.

    Returns ``(amount, currency)``, or ``None`` when the payload carries a
    total/currency that can never be valid. That is a *permanent* defect:
    Stripe redelivers the identical payload, so failing the event would burn
    the retry budget on a poison message that can never succeed. The
    rejection is logged and the event acknowledged instead.
    """
    raw_total = invoice_obj.get("total")
    raw_currency = invoice_obj.get("currency") or settings.DEFAULT_CURRENCY
    try:
        currency = validate_currency(raw_currency)
        total_minor = Decimal(str(raw_total))
        if total_minor != total_minor.to_integral_value():
            raise CurrencyError(
                f"total {raw_total!r} is not a whole number of {currency} minor units"
            )
        amount = from_minor_units(int(total_minor), currency)
    except (ArithmeticError, TypeError, ValueError) as exc:
        # CurrencyError is a ValueError; InvalidOperation is an ArithmeticError.
        logger.error(
            "Rejecting invoice %s: unusable total/currency (total=%r, currency=%r): %s",
            invoice_obj.get("id"),
            raw_total,
            raw_currency,
            exc,
        )
        return None
    return amount, currency


async def _handle_invoice_paid(
    event: dict[str, Any],
    service: BillingService,
) -> None:
    """Handle invoice.paid.

    Records the invoice payment in our local Invoice table.
    Deduplicates on stripe_invoice_id (unique constraint).
    """
    invoice_obj = event["data"]["object"]
    stripe_invoice_id = invoice_obj.get("id")
    if not stripe_invoice_id:
        return

    # Dedupe on Stripe invoice ID.
    existing = await service.inv_repo.get_by_stripe_invoice_id(stripe_invoice_id)
    if existing:
        logger.info(
            "Invoice %s already recorded (stripe_invoice_id=%s), skipping",
            existing.id,
            stripe_invoice_id,
        )
        return

    # Extract user_id from subscription line metadata.
    lines = invoice_obj.get("lines", {}).get("data", [])
    for line in lines:
        metadata = line.get("metadata", {})
        user_id_str = metadata.get("user_id")
        if user_id_str:
            user_id = UUID(user_id_str)
            converted = _invoice_amount_major_units(invoice_obj)
            if converted is None:
                # Permanent rejection (already logged). Acknowledging stops
                # Stripe re-delivering a payload that can never succeed.
                return
            amount, currency = converted

            new_inv = await service.inv_repo.create(
                user_id=user_id,
                amount=amount,
                currency=currency,
                subscription_id=None,
                stripe_invoice_id=stripe_invoice_id,
            )
            new_inv.status = InvoiceStatus.PAID
            new_inv.paid_at = naive_utc_now()
            logger.info(
                "Invoice payment recorded for user %s (amount=%s, stripe_invoice_id=%s)",
                user_id,
                amount,
                stripe_invoice_id,
            )
            break


async def _handle_payment_intent_succeeded(
    event: dict[str, Any],
    service: BillingService,
) -> None:
    """Handle a paid title. Checks the amount and currency against the server price, marks the
    invoice paid, and records the creator's share in the payout ledger once (keyed by payment
    intent). The creator is the one content-service names. Any mismatch raises BillingError.
    """
    pi = event["data"]["object"]
    pi_id = pi.get("id")
    if not pi_id:
        raise BillingError("Missing payment_intent id")
    # Step 1: read the amount and currency, and check the currency is the one we sell in.
    amount_minor = pi.get("amount")
    if amount_minor is None:
        amount_minor = pi.get("amount_received")
    if amount_minor is None:
        raise BillingError("Missing amount in payment_intent")
    try:
        amount_minor = int(amount_minor)
    except (TypeError, ValueError) as exc:
        raise BillingError(f"Invalid amount {amount_minor}") from exc
    currency_raw = pi.get("currency") or ""
    if not currency_raw:
        raise BillingError("Missing currency in payment_intent")
    currency = currency_raw.strip().upper()
    try:
        validate_currency(currency)
    except CurrencyError as exc:
        raise BillingError(str(exc)) from exc
    if currency != settings.DEFAULT_CURRENCY:
        raise BillingError(
            f"Currency mismatch: expected {settings.DEFAULT_CURRENCY} got {currency}"
        )

    amount = from_minor_units(amount_minor, currency)
    # Step 2: work out the creator's share, and find the title (stored purchase, else metadata).
    creator_share = BillingService.calculate_creator_share(amount)
    purchase = None
    content_id = None
    if hasattr(service.purchase_repo, "get_by_stripe_payment_intent_id"):
        purchase = await service.purchase_repo.get_by_stripe_payment_intent_id(pi_id)
    if purchase is not None:
        content_id = purchase.content_id
    else:
        metadata = pi.get("metadata") or {}
        content_id_str = metadata.get("content_id") or metadata.get("contentId")
        if content_id_str:
            try:
                content_id = UUID(str(content_id_str))
            except ValueError as exc:
                raise BillingError(
                    f"Invalid content_id in payment_intent metadata: {content_id_str}"
                ) from exc
        else:
            raise BillingError(
                "Missing content_id in payment_intent metadata and no purchase found for pi"
            )
    # Step 3: read the server price and creator from content-service; check the amount matches.
    try:
        canonical_price, authoritative_creator_id = await service._fetch_content_details(content_id)
    except ValueError as exc:
        raise BillingError(str(exc)) from exc
    expected_minor = to_minor_units(canonical_price, currency)
    if int(amount_minor) != expected_minor:
        raise BillingError(
            f"Amount mismatch: expected {expected_minor} got {amount_minor} for content {content_id}"
        )
    # Step 4: for a stored purchase, check amount, currency and invoice, then mark it paid.
    invoice = None
    if purchase is not None:
        try:
            purchase_minor = to_minor_units(purchase.price, purchase.currency)
        except CurrencyError as exc:
            raise BillingError(str(exc)) from exc
        if purchase_minor != expected_minor or purchase_minor != int(amount_minor):
            raise BillingError(
                f"Amount mismatch: purchase amount {purchase.price} vs payment {amount_minor}"
            )
        if purchase.currency.upper() != currency:
            raise BillingError(
                f"Currency mismatch: purchase currency {purchase.currency} vs payment {currency}"
            )
        if hasattr(service.inv_repo, "get_by_purchase_id"):
            invoice = await service.inv_repo.get_by_purchase_id(purchase.id)
        if invoice is not None:
            try:
                invoice_minor = to_minor_units(invoice.amount, invoice.currency)
            except CurrencyError as exc:
                raise BillingError(str(exc)) from exc
            if invoice_minor != int(amount_minor):
                raise BillingError(
                    f"Invoice amount mismatch: expected {invoice_minor} got {amount_minor}"
                )
            if invoice.currency.upper() != currency:
                raise BillingError(
                    f"Currency mismatch: invoice currency {invoice.currency} vs payment {currency}"
                )
            if invoice.status != InvoiceStatus.PAID:
                invoice.status = InvoiceStatus.PAID
                invoice.paid_at = naive_utc_now()
    # Step 5: save the creator's share in the payout ledger; the payment is the key (no repeats).
    idem_key = f"pi:{pi_id}"
    now = naive_utc_now()
    cycle_start = now
    cycle_end = now
    if purchase is not None:
        try:
            cycle_start = purchase.purchased_at or now
        except AttributeError:
            cycle_start = now
        if invoice is not None:
            try:
                cycle_start = invoice.issued_at or cycle_start
            except AttributeError:
                pass
    breakdown = {
        "type": "tvod",
        "content_id": str(content_id),
        "payment_intent": pi_id,
        "event_id": event.get("id"),
        "gross": str(amount),
        "currency": currency,
    }
    await service.accrue_payout(
        creator_id=authoritative_creator_id,
        amount=creator_share,
        currency=currency,
        idempotency_key=idem_key,
        cycle_start=cycle_start,
        cycle_end=cycle_end,
        breakdown=breakdown,
    )
    logger.info(
        "Payout accrual created: gross=%s creator_share=%s creator=%s pi=%s event=%s",
        amount,
        creator_share,
        authoritative_creator_id,
        pi_id,
        event.get("id"),
    )


async def _process_single_refund_obj(
    refund_obj: dict[str, Any],
    service: BillingService,
    charge_fallback: str | None = None,
    charge_obj: dict[str, Any] | None = None,
) -> None:
    """Turn one Stripe refund into a call to process_refund (amount, currency, user, invoice).

    A bad amount, currency or id raises BillingError.
    """
    refund_id = refund_obj.get("id")
    if not refund_id:
        return
    charge_id = refund_obj.get("charge") or charge_fallback or ""
    pi_id = refund_obj.get("payment_intent")
    if not pi_id and charge_obj:
        pi_id = charge_obj.get("payment_intent")
    stripe_invoice_id = None
    if charge_obj:
        stripe_invoice_id = charge_obj.get("invoice")
    amount_minor = refund_obj.get("amount")
    if amount_minor is None:
        amount_minor = refund_obj.get("amount_refunded", 0)
    try:
        amount_minor = int(amount_minor)
    except Exception as exc:
        raise BillingError(f"Invalid refund amount {amount_minor}") from exc
    currency_raw = refund_obj.get("currency") or ""
    if not currency_raw and charge_obj:
        currency_raw = charge_obj.get("currency", "usd")
    currency = (currency_raw or "usd").strip().upper()
    try:
        validate_currency(currency)
    except CurrencyError as exc:
        raise BillingError(str(exc)) from exc

    # Step 2: read the user and invoice ids from the metadata, if present.
    amount = from_minor_units(amount_minor, currency)
    user_id = None
    invoice_id = None
    metadata = refund_obj.get("metadata") or {}
    if not metadata and charge_obj:
        metadata = charge_obj.get("metadata") or {}
    if metadata.get("user_id"):
        try:
            user_id = UUID(str(metadata["user_id"]))
        except ValueError as exc:
            raise BillingError(f"Invalid user_id {metadata['user_id']}") from exc
    if metadata.get("invoice_id"):
        try:
            invoice_id = UUID(str(metadata["invoice_id"]))
        except ValueError as exc:
            raise BillingError(f"Invalid invoice_id {metadata['invoice_id']}") from exc
    # Step 3: hand the refund to the service, which records it once.
    reason = refund_obj.get("reason")
    await service.process_refund(
        refund_id=refund_id,
        charge_id=charge_id or "",
        amount=amount,
        currency=currency,
        invoice_id=invoice_id,
        user_id=user_id,
        reason=reason,
        payment_intent_id=str(pi_id) if pi_id else None,
        stripe_invoice_id=str(stripe_invoice_id) if stripe_invoice_id else None,
    )
    logger.info(
        "Refund %s processed for charge %s (amount=%s %s)",
        refund_id,
        charge_id,
        amount,
        currency,
    )


async def _handle_refund(
    event: dict[str, Any],
    service: BillingService,
) -> None:
    """Apply the refunds in a refund event.

    refund.created carries one refund. charge.refunded lists its refunds, or, if the list is
    missing, asks Stripe for the charge. If the charge cannot be read, a warning is logged and
    the function returns.
    """
    event_type = event.get("type")
    obj = event["data"]["object"]
    # Step 1: refund.created carries one refund.
    if event_type == "refund.created":
        await _process_single_refund_obj(obj, service)
    elif event_type == "charge.refunded":
        # Step 2: charge.refunded lists its refunds on the event.
        charge_id = obj.get("id")
        refunds = obj.get("refunds")
        data: list[dict[str, Any]] = []
        if isinstance(refunds, dict):
            data = refunds.get("data", []) or []
        elif isinstance(refunds, list):
            data = refunds
        if data:
            for refund_obj in data:
                await _process_single_refund_obj(
                    refund_obj, service, charge_fallback=charge_id, charge_obj=obj
                )
        else:
            # Step 3: if the list is missing, ask Stripe for the charge.
            # Only the Stripe lookup is tolerated: a failure while applying a
            # refund must reach the dispatcher so the inbox marks the event
            # FAILED and Stripe retries it, as in the embedded-refunds branch.
            try:
                await service.commit()
                charge_obj = await asyncio.to_thread(StripeClient.retrieve_charge, str(charge_id))
                refunds2 = charge_obj.get("refunds", {})
                rdata: list[dict[str, Any]] = []
                if isinstance(refunds2, dict):
                    rdata = refunds2.get("data", []) or []
                elif isinstance(refunds2, list):
                    rdata = refunds2
            except Exception as exc:
                logger.warning(
                    "charge.refunded %s without refunds data and lookup failed: %s", charge_id, exc
                )
                return
            if not rdata:
                logger.warning("charge.refunded %s has no refunds", charge_id)
                return
            for refund_obj in rdata:
                await _process_single_refund_obj(
                    refund_obj, service, charge_fallback=charge_id, charge_obj=charge_obj
                )


async def _handle_refund_event(event: dict[str, Any], service: BillingService) -> None:
    """Apply the refund amounts, then end or stop the subscription paid by that charge."""
    await _handle_refund(event, service)
    obj = event["data"]["object"]
    charge_id = obj.get("id") if event.get("type") == "charge.refunded" else obj.get("charge")
    if charge_id:
        # When the money went back, which may be long before this delivery.
        at = obj.get("created") if event.get("type") == "refund.created" else event.get("created")
        await end_for_charge(service.sub_repo, str(charge_id), refunded_at=at)


async def _handle_dispute_closed(event: dict[str, Any], service: BillingService) -> None:
    """Only a lost dispute counts; see ``end_for_charge``."""
    dispute = event["data"]["object"]
    if dispute.get("status") != "lost" or not dispute.get("charge"):
        return
    await end_for_charge(service.sub_repo, str(dispute["charge"]), lost=True)


# ---------------------------------------------------------------------------
# Event dispatcher
# ---------------------------------------------------------------------------

_EVENT_HANDLERS = {
    "checkout.session.completed": _handle_checkout_session_completed,
    "customer.subscription.updated": _handle_subscription_updated,
    "customer.subscription.deleted": _handle_subscription_deleted,
    "invoice.paid": _handle_invoice_paid,
    "payment_intent.succeeded": _handle_payment_intent_succeeded,
    "charge.refunded": _handle_refund_event,
    "refund.created": _handle_refund_event,
    "charge.dispute.closed": _handle_dispute_closed,
}


# ---------------------------------------------------------------------------
# Webhook endpoint
# ---------------------------------------------------------------------------


@router.post("/webhooks/stripe", include_in_schema=False)
async def stripe_webhook(
    request: Request,
    service: BillingService = Depends(get_billing_service),
    stripe_signature: str = Header(None, alias="Stripe-Signature"),
):
    """Receive and process Stripe webhook events.

    Durable idempotency flow (#47):
      1. Read the raw request body.
      2. Verify the Stripe signature.
      3. Claim the event in the durable inbox (INSERT ... ON CONFLICT).
         - If already PROCESSED: return 200 immediately.
         - If PROCESSING but stale: reclaim and retry.
         - If FAILED and attempts < max: reclaim and retry.
         - Else: return 200 (someone else is handling it).
      4. COMMIT the claim transaction (durable claim survives handler crash).
      5. Execute the handler.
      6. On success: mark PROCESSED + commit.
      7. On failure: mark FAILED + commit + return 500 so Stripe retries.
    """
    payload = await request.body()

    # Step 1: Verify signature (never skip).
    try:
        event = StripeClient.handle_webhook(payload, stripe_signature or "")
    except StripeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    event_type = event.get("type", "")
    event_id = event.get("id", "")

    # Step 2: Durable claim.
    claimed = await service.webhook_events_repo.claim(event_id, event_type)
    if not claimed:
        # Could be already PROCESSED, or PROCESSING not stale, or FAILED exhausted.
        logger.info("Event %s (%s) not claimed (already processed or busy)", event_id, event_type)
        return {"status": "ok", "idempotent": True}

    # Step 3: Commit the claim so it survives a handler crash.
    await service.commit()

    # Step 4: Dispatch.
    handler = _EVENT_HANDLERS.get(event_type)
    if handler is None:
        # Unhandled event types: mark as processed (we acknowledged receipt).
        await service.webhook_events_repo.complete(event_id)
        await service.commit()
        logger.info("Unhandled Stripe event type: %s (%s)", event_type, event_id)
        return {"status": "ok", "event_type": event_type, "handled": False}

    try:
        await handler(event, service)
        await service.webhook_events_repo.complete(event_id)
        await service.commit()
    except Exception as exc:
        logger.error("Error handling Stripe event %s (%s): %s", event_id, event_type, exc)
        # The handler exception aborts the session's transaction; roll back
        # before attempting the FAILED update or the inbox row would stay
        # PROCESSING and never become eligible for Stripe's retry.
        await service.rollback()
        await service.webhook_events_repo.fail(event_id, str(exc))
        await service.commit()
        raise HTTPException(status_code=500, detail="Webhook handler failed") from exc
    return {"status": "ok", "event_id": event_id, "handled": True}
