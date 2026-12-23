"""Pin the billing reads that are public *by design* (issue #1305).

``GET /floor/{region}``, ``/floors`` and ``/pool`` answer without a token on
purpose: they publish the creator-pay floor and the pool split, which
docs/PRODUCT_VISION.md 2.1/2.2 calls "transparent and auditable". The risk of
leaving them anonymous is a future change that adds per-creator or per-user data
to the same payloads, so these tests fix both halves of the decision: they must
stay reachable anonymously, and they must carry aggregates only.
"""

from datetime import datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from tests.test_billing_remaining import _app, _call, _svc

FLOOR_KEYS = {"region_code", "currency", "floor_low", "floor_high"}
POOL_KEYS = {
    "cycle_start",
    "cycle_end",
    "net_revenue",
    "pool_percentage",
    "pool_amount",
    "redistributed_amount",
}
FLOOR = SimpleNamespace(
    region_code="US", currency="USD", floor_low=Decimal("0.15"), floor_high=Decimal("0.30")
)
POOL = SimpleNamespace(
    cycle_start=datetime(2026, 1, 1),
    cycle_end=datetime(2026, 2, 1),
    net_revenue=Decimal("1000.00"),
    pool_percentage=Decimal("0.15"),
    pool_amount=Decimal("150.00"),
    redistributed_amount=Decimal("75.00"),
)


@pytest.mark.asyncio
async def test_floor_is_readable_anonymously_and_carries_aggregates_only():
    app = _app(_svc(get_floor=AsyncMock(return_value=FLOOR)))
    resp = await _call(app, "GET", "/api/v1/billing/floor/US")
    assert resp.status_code == 200
    assert set(resp.json()) == FLOOR_KEYS


@pytest.mark.asyncio
async def test_floors_list_is_readable_anonymously_and_carries_aggregates_only():
    app = _app(_svc(list_floors=AsyncMock(return_value=[FLOOR])))
    resp = await _call(app, "GET", "/api/v1/billing/floors")
    assert resp.status_code == 200
    assert all(set(item) == FLOOR_KEYS for item in resp.json())


@pytest.mark.asyncio
async def test_pool_is_readable_anonymously_and_carries_aggregates_only():
    app = _app(_svc(get_pool_status=AsyncMock(return_value=POOL)))
    resp = await _call(app, "GET", "/api/v1/billing/pool")
    assert resp.status_code == 200
    assert set(resp.json()) == POOL_KEYS


@pytest.mark.asyncio
async def test_per_creator_payout_history_still_refuses_anonymous_callers():
    # The control: the public reads above are the exception, not the pattern.
    app = _app(_svc())
    resp = await _call(app, "GET", "/api/v1/billing/payouts/00000000-0000-0000-0000-000000000001")
    assert resp.status_code == 401
