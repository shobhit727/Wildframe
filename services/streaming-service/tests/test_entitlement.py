"""May this account play this title now?"""

from uuid import uuid4

import httpx
import pytest

from app import entitlement
from app.core.settings import settings

pytestmark = [pytest.mark.asyncio, pytest.mark.real_entitlement]


class Platform:
    """content-service and billing, as entitlement sees them."""

    def __init__(self, premium=True, price=None):
        self.terms = {"content_id": str(uuid4()), "is_premium": premium, "price_usd": price}
        self.rights = {"subscribed": False, "purchased": False}
        self.billing_up = True
        self.billing_calls = 0

    def __call__(self, request):
        assert request.headers["x-internal-token"]
        if request.url.host == "content":
            return httpx.Response(200, json=self.terms)
        self.billing_calls += 1
        if not self.billing_up:
            return httpx.Response(503)
        return httpx.Response(200, json=self.rights)


@pytest.fixture
def platform(monkeypatch):
    for name, value in {
        "CONTENT_SERVICE_URL": "http://content",
        "BILLING_SERVICE_URL": "http://billing",
        "CONTENT_INTERNAL_TOKEN": "c",
        "BILLING_INTERNAL_TOKEN": "b",
    }.items():
        monkeypatch.setattr(settings, name, value)
    fake = Platform()
    monkeypatch.setattr(entitlement, "_transport", httpx.MockTransport(fake))
    entitlement.clear_cache()
    return fake


@pytest.fixture
def clock(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(entitlement, "_now", lambda: now[0])
    return now


USER, TITLE = uuid4(), uuid4()


async def _ask():
    return await entitlement.may_play(USER, TITLE, None)


async def test_without_a_plan_or_purchase_a_premium_title_is_refused(platform):
    assert await _ask() == entitlement.Decision(False, "payment_required")


@pytest.mark.parametrize(
    "premium,price,rights,allowed",
    [
        (True, None, {"subscribed": True}, True),
        (True, 3.99, {"purchased": True}, True),
        (False, 3.99, {"subscribed": True}, False),
        (False, 3.99, {"purchased": True}, True),
        (False, None, {}, True),
    ],
)
async def test_the_access_rule(platform, premium, price, rights, allowed):
    platform.terms.update(is_premium=premium, price_usd=price)
    platform.rights.update(rights)
    assert (await _ask()).allowed is allowed


async def test_billing_down_and_never_seen_is_refused(platform):
    platform.billing_up = False
    assert await _ask() == entitlement.Decision(False, "unavailable")


async def test_a_recent_allow_carries_a_viewer_through_a_short_outage(platform, clock):
    platform.rights["subscribed"] = True
    assert (await _ask()).allowed
    platform.billing_up = False
    clock[0] += settings.ENTITLEMENT_CACHE_SECONDS + 1
    assert (await _ask()).allowed
    clock[0] += settings.ENTITLEMENT_GRACE_SECONDS
    assert await _ask() == entitlement.Decision(False, "unavailable")


async def test_an_allow_is_reused_briefly_and_then_asked_again(platform, clock):
    platform.rights["subscribed"] = True
    await _ask()
    await _ask()
    assert platform.billing_calls == 1
    platform.rights["subscribed"] = False
    clock[0] += settings.ENTITLEMENT_CACHE_SECONDS + 1
    assert await _ask() == entitlement.Decision(False, "payment_required")
    # The refusal replaced the allow: an outage now cannot bring it back.
    platform.billing_up = False
    assert not (await _ask()).allowed


async def test_a_refusal_is_never_cached(platform):
    await _ask()
    platform.rights["subscribed"] = True
    assert (await _ask()).allowed


async def test_an_unpublished_title_is_not_available(platform, monkeypatch):
    monkeypatch.setattr(
        entitlement, "_transport", httpx.MockTransport(lambda r: httpx.Response(404))
    )
    assert await _ask() == entitlement.Decision(False, "not_available")


async def test_no_configured_keys_means_no_playback(platform, monkeypatch):
    monkeypatch.setattr(settings, "CONTENT_INTERNAL_TOKEN", "")
    assert await _ask() == entitlement.Decision(False, "unavailable")


@pytest.mark.parametrize(
    "reason,status", [("payment_required", 402), ("not_available", 404), ("unavailable", 503)]
)
async def test_require_play_maps_a_refusal_to_a_status(monkeypatch, reason, status):
    async def refuse(*args):
        return entitlement.Decision(False, reason)

    monkeypatch.setattr(entitlement, "may_play", refuse)
    with pytest.raises(Exception) as exc:
        await entitlement.require_play(USER, TITLE, None)
    assert exc.value.status_code == status
