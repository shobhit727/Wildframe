# ruff: noqa: F811
"""Playback asks billing what an account has paid for."""

# covers: billing-service | GET /api/v1/internal/entitlements/{user_id} | authn,authz,contract,fuzz,ratelimit

from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.core.database import get_db
from app.core.settings import settings
from app.main import app
from app.models import RevenueTier, SubscriptionStatus
from app.repositories import (
    InvoiceRepository,
    PurchaseRepository,
    RefundRepository,
    SubscriptionRepository,
)
from tests.test_repositories import db_session  # noqa: F401  - fixture

TOKEN = "billing-internal-token-for-tests-0123456789"
HEADERS = {"X-Internal-Token": TOKEN}


@pytest_asyncio.fixture
async def client(db_session, monkeypatch):  # noqa: F811
    async def session():
        yield db_session

    monkeypatch.setattr(settings, "INTERNAL_API_TOKEN", TOKEN)
    app.dependency_overrides[get_db] = session
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as http:
        yield http
    app.dependency_overrides.pop(get_db, None)


async def _ask(client, user_id, content_id=None):
    params = {"content_id": str(content_id)} if content_id else {}
    response = await client.get(
        f"/api/v1/internal/entitlements/{user_id}", params=params, headers=HEADERS
    )
    assert response.status_code == 200
    return response.json()


async def test_an_account_with_nothing_has_nothing(client):
    nothing = {"subscribed": False, "purchased": False, "card_country": None}
    assert await _ask(client, uuid4(), uuid4()) == nothing


@pytest.mark.parametrize(
    "tier,status,active,expected",
    [
        (RevenueTier.SVOD, SubscriptionStatus.ACTIVE, True, True),
        (RevenueTier.SVOD, SubscriptionStatus.CANCELLED, False, False),
        (RevenueTier.SVOD, SubscriptionStatus.ACTIVE, False, False),
        (RevenueTier.AVOD, SubscriptionStatus.ACTIVE, True, False),
    ],
)
async def test_only_a_live_paid_plan_counts(client, db_session, tier, status, active, expected):
    user_id = uuid4()
    sub = await SubscriptionRepository(db_session).create(user_id, tier, Decimal("7.99"))
    sub.status, sub.is_active = status, active
    await db_session.flush()
    assert (await _ask(client, user_id))["subscribed"] is expected


async def test_a_purchase_counts_until_it_is_refunded(client, db_session):
    user_id, content_id = uuid4(), uuid4()
    purchase = await PurchaseRepository(db_session).create(
        user_id=user_id, content_id=content_id, price=Decimal("3.99"), idempotency_key=str(uuid4())
    )
    assert (await _ask(client, user_id, content_id))["purchased"] is True
    assert (await _ask(client, user_id, uuid4()))["purchased"] is False
    purchase.refunded_at = datetime.now(UTC).replace(tzinfo=None)
    await db_session.flush()
    assert (await _ask(client, user_id, content_id))["purchased"] is False


async def test_a_purchase_refunded_through_its_invoice_stops_counting(client, db_session):
    user_id, content_id = uuid4(), uuid4()
    purchase = await PurchaseRepository(db_session).create(
        user_id=user_id, content_id=content_id, price=Decimal("3.99"), idempotency_key=str(uuid4())
    )
    invoice = await InvoiceRepository(db_session).create(
        user_id=user_id, amount=Decimal("3.99"), currency="USD", purchase_id=purchase.id
    )
    await db_session.flush()
    refunds = RefundRepository(db_session)
    assert await refunds.apply_to_invoice(invoice.id, Decimal("1.00"))
    assert (await _ask(client, user_id, content_id))["purchased"] is True  # part of the money
    assert await refunds.apply_to_invoice(invoice.id, Decimal("2.99"))
    assert (await _ask(client, user_id, content_id))["purchased"] is False


@pytest.mark.parametrize("headers", [{}, {"X-Internal-Token": "wrong"}])
async def test_it_needs_the_service_token(client, headers):
    response = await client.get(f"/api/v1/internal/entitlements/{uuid4()}", headers=headers)
    assert response.status_code == 401


async def test_it_is_off_without_a_configured_token(client, monkeypatch):
    monkeypatch.setattr(settings, "INTERNAL_API_TOKEN", "")
    response = await client.get(f"/api/v1/internal/entitlements/{uuid4()}", headers=HEADERS)
    assert response.status_code == 503


@pytest.mark.parametrize("junk", ["x", "1 OR 1=1", "0" * 500])
async def test_junk_ids_are_rejected(client, junk):
    response = await client.get(
        f"/api/v1/internal/entitlements/{uuid4()}", params={"content_id": junk}, headers=HEADERS
    )
    assert response.status_code == 422 and "detail" in response.json()
