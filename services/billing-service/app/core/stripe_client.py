"""Stripe Connect client for the Wildframe billing service.

Wraps the Stripe SDK to provide:
  - SVOD subscription checkout sessions (recurring $7.99/mo)
  - TVOD one-off purchase checkout sessions
  - Webhook signature verification + event parsing
  - Stripe Connect account onboarding for creators
  - Transfers to creator Connect accounts (idempotent payouts)

All methods raise StripeError on failure so callers can translate
into domain-specific errors.

#67: Stripe SDK retry/timeout policy
  - max_network_retries = 1 (only safe operations are retried)
  - default_http_client = RequestsClient with a bounded timeout
  - Transfer idempotency already handled via idempotency_key at call site
"""

import logging
from typing import Any
from decimal import Decimal
from uuid import UUID

import stripe
from stripe import (
    SignatureVerificationError as _StripeSignatureError,
    StripeError as _StripeError,
)

from app.core.money import to_minor_units, validate_currency
from app.core.settings import Settings, settings

logger = logging.getLogger(__name__)

# Stripe SDK global retry/timeout policy (#67).
# Only safe operations (idempotent GET, idempotent POST with idempotency_key)
# are retried by the SDK. We set 1 retry and a bounded timeout so a slow
# Stripe response cannot hang a webhook handler indefinitely.
# Budget: 8 s * (1 + 1 retry) + <= 2 s backoff = 18 s worst case, under the 30 s
# idle_in_transaction_session_timeout, because refund handling calls Stripe inside
# an open transaction holding an advisory lock.
stripe.max_network_retries = 1
_STRIPE_HTTP_TIMEOUT_SECONDS = 8
# A concrete client: the bare ``stripe.HTTPClient`` base class has no ``name``
# and made every SDK call raise AttributeError.
stripe.default_http_client = stripe.RequestsClient(timeout=_STRIPE_HTTP_TIMEOUT_SECONDS)


def configure_stripe_sdk(config: Settings) -> None:
    """Apply credentials and the optional API base URL to the Stripe SDK.

    The only place the SDK's ``api_base`` is set. ``STRIPE_API_BASE`` is None
    in production (the real Stripe); the compose ``e2e`` profile points it at
    stripe-mock.
    """
    stripe.api_key = config.STRIPE_API_KEY
    if config.STRIPE_API_BASE:
        stripe.api_base = config.STRIPE_API_BASE


# Configure the Stripe SDK once at module load.
configure_stripe_sdk(settings)


class StripeError(Exception):
    """Raised when a Stripe API call fails."""


class StripeClient:
    """Low-level Stripe Connect integration.

    Methods annotated ``-> Any`` return the Stripe SDK's own object types
    (``Session``, ``Account``, ``Transfer``), which expose attributes such as
    ``.url``. They were annotated ``dict[str, Any]``, which was false and made
    every attribute access on them a type error at the call site.

    Each method corresponds to a single Stripe API interaction and
    handles the most common Stripe errors, logging them and raising
    a domain-friendly StripeError.
    """

    # -----------------------------------------------------------------------
    # SVOD subscription checkout
    # -----------------------------------------------------------------------

    @staticmethod
    def create_checkout_session(
        user_id: UUID,
        price_id: str,
        tier: str,
        success_url: str,
        cancel_url: str,
        idempotency_key: str | None = None,
        customer_id: str | None = None,
    ) -> Any:
        """Create a Stripe Checkout Session for an SVOD subscription.

        The session is created in ``subscription`` mode so Stripe
        automatically handles recurring billing. We pass the user_id
        and tier in ``client_reference_id`` / ``metadata`` so the
        webhook handler can correlate the event back to our domain.

        Returns the Stripe Session object (as a dict-like object).
        """
        existing: dict[str, Any] = {}
        if customer_id:
            existing["customer"] = customer_id
            existing["customer_update"] = {"address": "auto", "name": "auto"}
        try:
            session = stripe.checkout.Session.create(
                payment_method_types=["card"],
                mode="subscription",
                line_items=[{"price": price_id, "quantity": 1}],
                success_url=success_url,
                cancel_url=cancel_url,
                client_reference_id=str(user_id),
                metadata={
                    "user_id": str(user_id),
                    "tier": tier,
                },
                idempotency_key=idempotency_key,
                # Indian Stripe accounts must hold the name and billing address
                # of customers abroad, renewals included: collect and keep them
                # on the Customer (docs.stripe.com/india-exports).
                billing_address_collection="required",
                **existing,
                # Session metadata is NOT copied to the Subscription Stripe
                # creates. Without this the subscription.updated/deleted events
                # carry no user_id and are never applied.
                subscription_data={
                    "metadata": {
                        "user_id": str(user_id),
                        "tier": tier,
                    },
                },
            )
            logger.info(
                "Created SVOD checkout session for user %s (tier=%s): %s",
                user_id,
                tier,
                session.id,
            )
            return session
        except _StripeError as exc:
            logger.error("Stripe create_checkout_session failed: %s", exc)
            raise StripeError(f"Failed to create checkout session: {exc}") from exc

    # -----------------------------------------------------------------------
    # TVOD one-off purchase checkout
    # -----------------------------------------------------------------------

    @staticmethod
    def create_tvod_purchase_session(
        user_id: UUID,
        content_id: UUID,
        price: Decimal,
        success_url: str,
        cancel_url: str,
    ) -> Any:
        """Create a Stripe Checkout Session for a one-off TVOD purchase.

        The session is created in ``payment`` mode. The price is passed
        as a PriceData object so each title can have its own price
        without pre-creating Stripe Price objects. Currency validated
        against ISO-4217; amount converted to minor units via to_minor_units.

        Returns the Stripe Session object.
        """
        validate_currency(settings.DEFAULT_CURRENCY)
        try:
            session = stripe.checkout.Session.create(
                payment_method_types=["card"],
                mode="payment",
                line_items=[
                    {
                        "price_data": {
                            "currency": settings.DEFAULT_CURRENCY.lower(),
                            "product_data": {
                                "name": f"Title {content_id}",
                                "metadata": {"content_id": str(content_id)},
                            },
                            "unit_amount": to_minor_units(price, settings.DEFAULT_CURRENCY),
                        },
                        "quantity": 1,
                    }
                ],
                billing_address_collection="required",  # export rule, as above
                success_url=success_url,
                cancel_url=cancel_url,
                client_reference_id=str(user_id),
                metadata={
                    "user_id": str(user_id),
                    "content_id": str(content_id),
                    "type": "tvod",
                },
            )
            logger.info(
                "Created TVOD checkout session for user %s (content=%s): %s",
                user_id,
                content_id,
                session.id,
            )
            return session
        except _StripeError as exc:
            logger.error("Stripe create_tvod_purchase_session failed: %s", exc)
            raise StripeError(f"Failed to create TVOD purchase session: {exc}") from exc

    # -----------------------------------------------------------------------
    # Webhook verification
    # -----------------------------------------------------------------------

    @staticmethod
    def handle_webhook(payload: bytes, sig_header: str) -> dict[str, Any]:
        """Verify and parse a Stripe webhook event.

        Uses the raw request body (not the parsed JSON) because
        Stripe's signature verification requires the exact bytes.

        Returns the parsed event dict on success.
        Raises StripeError if the signature is invalid.
        """
        if not settings.STRIPE_WEBHOOK_SECRET:
            raise StripeError("STRIPE_WEBHOOK_SECRET is not configured")

        try:
            event = stripe.Webhook.construct_event(
                payload,
                sig_header,
                settings.STRIPE_WEBHOOK_SECRET,
            )
            logger.info("Verified Stripe webhook event %s (%s)", event.id, event.type)
            return dict(event)
        except _StripeSignatureError as exc:
            logger.warning("Invalid Stripe webhook signature: %s", exc)
            raise StripeError("Invalid webhook signature") from exc
        except _StripeError as exc:
            logger.error("Stripe webhook construct_event failed: %s", exc)
            raise StripeError(f"Webhook processing error: {exc}") from exc

    # -----------------------------------------------------------------------
    # Stripe Connect — creator onboarding
    # -----------------------------------------------------------------------

    @staticmethod
    def create_connect_account(
        creator_id: UUID,
        country: str,
        email: str,
    ) -> Any:
        """Onboard a creator to Stripe Connect (Express account type).

        Express accounts are the recommended type for marketplaces —
        Stripe handles the dashboard, KYC, and payout UI for the
        creator. We store the returned account ID on the creator's
        profile so we can transfer to it later.

        Returns the Stripe Account object.
        """
        try:
            account = stripe.Account.create(
                type="express",
                country=country,
                email=email,
                metadata={
                    "creator_id": str(creator_id),
                    "platform": "wildframe",
                },
                capabilities={
                    "card_payments": {"requested": True},
                    "transfers": {"requested": True},
                },
            )
            logger.info(
                "Created Stripe Connect account for creator %s: %s",
                creator_id,
                account.id,
            )
            return account
        except _StripeError as exc:
            logger.error("Stripe create_connect_account failed: %s", exc)
            raise StripeError(f"Failed to create Connect account: {exc}") from exc

    # -----------------------------------------------------------------------
    # Stripe Connect — transfer to creator
    # -----------------------------------------------------------------------

    @staticmethod
    def transfer_to_creator(
        creator_stripe_account_id: str,
        amount: Decimal,
        idempotency_key: str,
    ) -> Any:
        """Transfer funds to a creator's Stripe Connect account.

        The amount is in the major currency unit (e.g. dollars) and
        Stripe converts to minor units internally. The idempotency_key is
        forwarded to Stripe so retried calls don't create duplicate
        transfers.

        Returns the Stripe Transfer object.
        """
        validate_currency(settings.DEFAULT_CURRENCY)
        try:
            transfer = stripe.Transfer.create(
                amount=to_minor_units(amount, settings.DEFAULT_CURRENCY),
                currency=settings.DEFAULT_CURRENCY.lower(),
                destination=creator_stripe_account_id,
                metadata={"platform": "wildframe"},
                idempotency_key=idempotency_key,
            )
            logger.info(
                "Transferred %s %s to creator account %s (transfer=%s, idem_key=%s)",
                amount,
                settings.DEFAULT_CURRENCY,
                creator_stripe_account_id,
                transfer.id,
                idempotency_key,
            )
            return transfer
        except _StripeError as exc:
            logger.error("Stripe transfer_to_creator failed: %s", exc)
            raise StripeError(f"Failed to transfer to creator: {exc}") from exc

    @staticmethod
    def retrieve_subscription(subscription_id: str) -> dict[str, Any]:
        """Current state of a Stripe subscription (the source of truth)."""
        try:
            obj = stripe.Subscription.retrieve(subscription_id)
            return dict(obj) if not isinstance(obj, dict) else obj
        except _StripeError as exc:
            raise StripeError(f"Failed to retrieve subscription {subscription_id}: {exc}") from exc

    @staticmethod
    def find_checkout_session_for_subscription(subscription_id: str) -> dict[str, Any] | None:
        """The Checkout Session that created ``subscription_id``, if any.

        Used for subscriptions created before checkout set
        ``subscription_data.metadata``: the session still carries our
        ``client_reference_id`` (the user id).
        """
        try:
            page: Any = stripe.checkout.Session.list(subscription=subscription_id, limit=1)
            data = page["data"]
            if not data:
                return None
            first = data[0]
            return dict(first) if not isinstance(first, dict) else first
        except _StripeError as exc:
            raise StripeError(
                f"Failed to look up checkout session for subscription {subscription_id}: {exc}"
            ) from exc

    @staticmethod
    def find_subscriptions(
        customer_ids: list[str], subscription_ids: list[str]
    ) -> list[dict[str, Any]]:
        """Stripe's current view of these subscriptions and of every one of these customers.

        No Search API: it is unavailable in some countries and lags. ``retrieve``
        and listing by customer are consistent. Ended ones are included; a
        subscription id Stripe does not know is absent.
        """
        found: dict[str, Any] = {}
        customers = list(customer_ids)
        try:
            for sub_id in subscription_ids:
                try:
                    found[sub_id] = stripe.Subscription.retrieve(sub_id)
                except stripe.InvalidRequestError as exc:
                    if exc.code != "resource_missing":
                        raise
                    continue
                customer = found[sub_id].get("customer")
                if customer and customer not in customers:
                    customers.append(customer)
            for customer in customers:
                try:
                    page: Any = stripe.Subscription.list(customer=customer, status="all", limit=100)
                    for item in page.auto_paging_iter():
                        found[item["id"]] = item
                except stripe.InvalidRequestError as exc:
                    if exc.code != "resource_missing":  # a deleted customer
                        raise
        except _StripeError as exc:
            raise StripeError(f"Failed to read subscriptions: {exc}") from exc
        return [dict(s) for s in found.values()]

    @staticmethod
    def list_subscriptions() -> list[dict[str, Any]]:
        """Every subscription Stripe has not cancelled, 100 to a request."""
        try:
            page: Any = stripe.Subscription.list(limit=100)
            return [dict(s) for s in page.auto_paging_iter()]
        except _StripeError as exc:
            raise StripeError(f"Failed to list subscriptions: {exc}") from exc

    @staticmethod
    def customer_user_id(customer_id: str) -> str | None:
        """The user id stored on a Stripe customer's metadata, or None if it has none. Raises
        StripeError on failure.
        """
        try:
            customer: Any = stripe.Customer.retrieve(customer_id)
        except _StripeError as exc:
            raise StripeError(f"Failed to read customer {customer_id}: {exc}") from exc
        metadata = customer.get("metadata") or {}
        return metadata["user_id"] if "user_id" in metadata else None

    @staticmethod
    def end_subscription(subscription_id: str) -> dict[str, Any]:
        """End it now and stop collecting what is still open. Nothing is written off."""
        try:
            open_invoices: Any = stripe.Invoice.list(
                subscription=subscription_id, status="open", limit=100
            )
            for invoice in open_invoices.auto_paging_iter():
                stripe.Invoice.modify(invoice["id"], auto_advance=False)
            return dict(stripe.Subscription.cancel(subscription_id))
        except _StripeError as exc:
            raise StripeError(f"Failed to end subscription {subscription_id}: {exc}") from exc

    @staticmethod
    def invoice_subscription(invoice_id: str) -> tuple[str | None, int]:
        """The subscription an invoice billed, and when what it paid for ends."""
        try:
            invoice: Any = stripe.Invoice.retrieve(invoice_id)
        except _StripeError as exc:
            raise StripeError(f"Failed to read invoice {invoice_id}: {exc}") from exc
        # Newer API versions keep it under ``parent``.
        parent = invoice.get("parent") or {}
        details = parent.get("subscription_details") or {}
        found = invoice.get("subscription") or details.get("subscription")
        # The lines carry the service period; the invoice's own period_end does not.
        lines = (invoice.get("lines") or {}).get("data") or []
        end = max((line["period"]["end"] for line in lines if line.get("period")), default=0)
        return (str(found) if found else None), end

    @staticmethod
    def returned_charges(refunds_since: int, disputes_since: int) -> list[tuple[str, bool, int]]:
        """(charge id, dispute lost, when last refunded) for recent refunds and lost disputes."""
        try:
            refunds: Any = stripe.Refund.list(created={"gte": refunds_since}, limit=100)
            disputes: Any = stripe.Dispute.list(created={"gte": disputes_since}, limit=100)
            refunded: dict[str, int] = {}
            for refund in refunds.auto_paging_iter():
                if charge := refund.get("charge"):
                    refunded[charge] = max(refunded.get(charge, 0), refund["created"])
            found = [(charge, False, at) for charge, at in refunded.items()]
            found += [
                (d["charge"], True, 0)
                for d in disputes.auto_paging_iter()
                if d.get("status") == "lost" and d.get("charge")
            ]
        except _StripeError as exc:
            raise StripeError(f"Failed to list refunds and disputes: {exc}") from exc
        return found

    @staticmethod
    def customer_exists(customer_id: str) -> bool:
        """True if the Stripe customer exists and is not deleted. False if Stripe says it is
        missing. Other errors raise StripeError.
        """
        try:
            customer: Any = stripe.Customer.retrieve(customer_id)
        except stripe.InvalidRequestError as exc:
            if exc.code == "resource_missing":
                return False
            raise StripeError(f"Failed to read customer {customer_id}: {exc}") from exc
        except _StripeError as exc:
            raise StripeError(f"Failed to read customer {customer_id}: {exc}") from exc
        return not customer.get("deleted")

    @staticmethod
    def invoice_customer(invoice_id: str) -> str | None:
        """The Stripe customer id of an invoice, or None if the invoice is missing (for example from
        an earlier Stripe account).
        """
        try:
            customer = stripe.Invoice.retrieve(invoice_id).get("customer")
        except stripe.InvalidRequestError as exc:
            if exc.code == "resource_missing":  # e.g. from an earlier Stripe account
                return None
            raise StripeError(f"Failed to read invoice {invoice_id}: {exc}") from exc
        except _StripeError as exc:
            raise StripeError(f"Failed to read invoice {invoice_id}: {exc}") from exc
        return str(customer) if customer else None

    @staticmethod
    def create_customer(user_id: UUID, replacing: str = "") -> str:
        """Create a Stripe customer for the user and return its id.

        The idempotency key makes a retry return the same customer. The "replacing" suffix gives a
        new key after an earlier customer was found to be gone.
        """
        try:
            customer = stripe.Customer.create(
                metadata={"user_id": str(user_id)}, idempotency_key=f"customer:{user_id}{replacing}"
            )
            return str(customer["id"])
        except _StripeError as exc:
            raise StripeError(f"Failed to create customer for {user_id}: {exc}") from exc

    @staticmethod
    def set_cancel_at_period_end(
        subscription_id: str, cancel: bool, idempotency_key: str
    ) -> dict[str, Any]:
        """Stop (or restore) renewal; the paid period itself is untouched."""
        try:
            obj = stripe.Subscription.modify(
                subscription_id,
                cancel_at_period_end=cancel,
                idempotency_key=idempotency_key,
            )
            return dict(obj)
        except _StripeError as exc:
            raise StripeError(f"Failed to update subscription {subscription_id}: {exc}") from exc

    @staticmethod
    def retrieve_checkout_session(session_id: str) -> dict[str, Any]:
        try:
            return dict(stripe.checkout.Session.retrieve(session_id))
        except _StripeError as exc:
            raise StripeError(f"Failed to retrieve checkout session {session_id}: {exc}") from exc

    @staticmethod
    def retrieve_refund(refund_id: str) -> dict[str, Any]:
        """Read a refund from Stripe as a plain dict. Raises StripeError on failure."""
        try:
            obj = stripe.Refund.retrieve(refund_id)
            return dict(obj) if not isinstance(obj, dict) else obj
        except _StripeError as exc:
            raise StripeError(f"Failed to retrieve refund {refund_id}: {exc}") from exc

    @staticmethod
    def retrieve_charge(charge_id: str) -> dict[str, Any]:
        """Read a charge from Stripe as a plain dict. Raises StripeError on failure."""
        try:
            obj = stripe.Charge.retrieve(charge_id)
            return dict(obj) if not isinstance(obj, dict) else obj
        except _StripeError as exc:
            raise StripeError(f"Failed to retrieve charge {charge_id}: {exc}") from exc

    @staticmethod
    def retrieve_payment_intent(pi_id: str) -> dict[str, Any]:
        """Read a payment intent from Stripe as a plain dict. Raises StripeError on failure."""
        try:
            obj = stripe.PaymentIntent.retrieve(pi_id)
            return dict(obj) if not isinstance(obj, dict) else obj
        except _StripeError as exc:
            raise StripeError(f"Failed to retrieve payment_intent {pi_id}: {exc}") from exc
