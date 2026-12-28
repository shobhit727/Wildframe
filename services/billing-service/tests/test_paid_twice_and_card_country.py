# ruff: noqa: F811
"""Every paid checkout is recorded, and the card's country is kept."""

from decimal import Decimal
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest

from app.api.webhook_routes import _EVENT_HANDLERS, get_billing_service
from app.repositories import (
    CardCountryRepository,
    InvoiceRepository,
    PurchaseRepository,
    RefundRepository,
    SubscriptionRepository,
)
from app.services import BillingService
from tests.test_entitlement_api import _ask, client  # noqa: F401  - fixture
from tests.test_repositories import db_session  # noqa: F401  - fixture


async def _service(db_session) -> BillingService:  # noqa: F811
    service = await get_billing_service(db_session)
    service._fetch_content_price = AsyncMock(return_value=Decimal("3.99"))
    return service


async def _refund(db_session, purchase) -> None:  # noqa: F811
    invoice = await InvoiceRepository(db_session).get_by_purchase_id(purchase.id)
    assert await RefundRepository(db_session).apply_to_invoice(invoice.id, invoice.amount)


async def test_a_second_paid_checkout_is_recorded_and_can_be_refunded(db_session, client):
    service, user, title = await _service(db_session), uuid4(), uuid4()
    first = await service.purchase_title(user, title, stripe_payment_intent_id="pi_1")
    second = await service.purchase_title(user, title, stripe_payment_intent_id="pi_2")
    assert second.id != first.id
    repo = PurchaseRepository(db_session)
    assert (await repo.get_by_stripe_payment_intent_id("pi_2")).id == second.id
    assert await InvoiceRepository(db_session).get_by_purchase_id(second.id)
    await _refund(db_session, second)  # the extra money goes back
    assert (await _ask(client, user, title))["purchased"] is True
    await _refund(db_session, first)
    assert (await _ask(client, user, title))["purchased"] is False


async def test_a_delivery_of_the_same_payment_adds_nothing(db_session):
    service, user, title = await _service(db_session), uuid4(), uuid4()
    first = await service.purchase_title(user, title, stripe_payment_intent_id="pi_3")
    again = await service.purchase_title(user, title, stripe_payment_intent_id="pi_3")
    assert again.id == first.id


async def test_buying_again_after_a_refund_gives_the_title_back(db_session, client):
    service, user, title = await _service(db_session), uuid4(), uuid4()
    first = await service.purchase_title(user, title, stripe_payment_intent_id="pi_4")
    await _refund(db_session, first)
    await service.purchase_title(user, title, stripe_payment_intent_id="pi_5")
    assert (await _ask(client, user, title))["purchased"] is True


def _charge(created: int, country: str | None, **charge) -> dict:
    card = {"payment_method_details": {"card": {"country": country}}}
    return {"created": created, "data": {"object": {**card, **charge}}}


async def test_the_card_country_is_the_latest_charge_of_the_account(db_session, client):
    service, user = await _service(db_session), uuid4()
    handle = _EVENT_HANDLERS["charge.succeeded"]
    assert (await _ask(client, user))["card_country"] is None
    await handle(_charge(100, "IN", metadata={"user_id": str(user)}), service)
    assert (await _ask(client, user))["card_country"] == "IN"
    # A subscription's charge names only the Stripe customer, possibly before
    # checkout has tied that customer to the account.
    await handle(_charge(200, "gb", customer="cus_1", metadata={}), service)
    await SubscriptionRepository(db_session).add_customer_id(user, "cus_1")
    assert (await _ask(client, user))["card_country"] == "GB"
    await handle(_charge(150, "US", customer="cus_1"), service)  # delivered late
    assert (await _ask(client, user))["card_country"] == "GB"


@pytest.mark.parametrize(
    "charge",
    [
        {"payment_method_details": {"card": {"country": None}}, "customer": "cus_2"},
        {"payment_method_details": {"upi": {}}, "customer": "cus_2"},
        {"payment_method_details": {"card": {"country": "IN"}}},  # no owner
        {"payment_method_details": {"card": {"country": "IN"}}, "metadata": {"user_id": "x"}},
    ],
)
async def test_a_charge_that_says_nothing_is_left_alone(db_session, charge):
    await _EVENT_HANDLERS["charge.succeeded"](
        {"created": 1, "data": {"object": charge}}, await _service(db_session)
    )
    assert await CardCountryRepository(db_session).latest(["cus_2", "user:x"]) is None


@pytest.mark.parametrize("status,kept", [("lost", False), ("won", True)])
async def test_a_lost_dispute_takes_a_bought_title_away(db_session, client, status, kept):
    service, user, title = await _service(db_session), uuid4(), uuid4()
    await service.purchase_title(user, title, stripe_payment_intent_id=f"pi_{status}")
    dispute = {"status": status, "payment_intent": f"pi_{status}", "charge": "ch_1"}
    with patch("app.api.webhook_routes.end_for_charge", AsyncMock()):
        await _EVENT_HANDLERS["charge.dispute.closed"]({"data": {"object": dispute}}, service)
    assert (await _ask(client, user, title))["purchased"] is kept
