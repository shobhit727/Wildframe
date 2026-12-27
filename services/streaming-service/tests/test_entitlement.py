"""May this account play this title now?"""

from uuid import uuid4

import httpx
import pytest

from app import entitlement
from app.core import licence
from app.core.settings import settings

pytestmark = [pytest.mark.asyncio, pytest.mark.real_entitlement]


class Platform:
    """content-service and billing, as entitlement sees them."""

    def __init__(self, premium=True, price=None):
        self.job = uuid4()
        self.terms = {
            "content_id": str(uuid4()),
            "is_premium": premium,
            "price_usd": price,
            "job_id": str(self.job),
        }
        self.rights = {"subscribed": False, "purchased": False}
        self.billing_up = True
        self.billing_calls = 0
        self.licensed_in = {"IN", "GB"}

    def availability(self, request):
        country = request.url.params.get("country")
        return httpx.Response(
            200, json={"available": country in self.licensed_in, "available_until": None}
        )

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
    monkeypatch.setattr(licence, "_transport", httpx.MockTransport(fake.availability))
    entitlement.clear_cache()
    return fake


@pytest.fixture
def clock(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(entitlement, "_now", lambda: now[0])
    return now


USER, TITLE = uuid4(), uuid4()


async def _ask(country="IN"):
    return await entitlement.may_play(USER, TITLE, None, country)


async def test_without_a_plan_or_purchase_a_premium_title_is_refused(platform):
    assert await _ask() == entitlement.Decision(False, "payment_required")


@pytest.mark.parametrize("free_plan", [False, True])
@pytest.mark.parametrize(
    "premium,price,rights,allowed",
    [
        (True, None, {"subscribed": True}, True),
        (True, 3.99, {"purchased": True}, True),
        (False, 3.99, {"subscribed": True}, False),
        (False, 3.99, {"purchased": True}, True),
        (False, None, {"subscribed": True}, True),
        (False, None, {"purchased": True}, True),
        (True, None, {}, False),
    ],
)
async def test_the_access_rule(platform, monkeypatch, free_plan, premium, price, rights, allowed):
    monkeypatch.setattr(settings, "FREE_PLAN_ENABLED", free_plan)
    platform.terms.update(is_premium=premium, price_usd=price)
    platform.rights.update(rights)
    assert (await _ask()).allowed is allowed


def test_the_free_plan_is_off_unless_switched_on():
    assert type(settings).model_fields["FREE_PLAN_ENABLED"].default is False


async def test_without_the_free_plan_an_ordinary_title_needs_a_plan(platform):
    platform.terms.update(is_premium=False, price_usd=None)
    assert await _ask() == entitlement.Decision(False, "payment_required")


async def test_with_the_free_plan_an_ordinary_title_plays_without_one(platform, monkeypatch):
    monkeypatch.setattr(settings, "FREE_PLAN_ENABLED", True)
    platform.terms.update(is_premium=False, price_usd=None)
    platform.billing_up = False  # billing is not even asked
    assert (await _ask()).allowed
    assert platform.billing_calls == 0


async def test_licensed_elsewhere_refused_here(platform):
    platform.rights["subscribed"] = True
    assert (await _ask("GB")).allowed
    # The cached allow does not carry a title into another country.
    assert await _ask("FR") == entitlement.Decision(False, "not_licensed_here")


async def test_billing_down_and_never_seen_is_refused(platform):
    platform.billing_up = False
    assert await _ask() == entitlement.Decision(False, "unavailable")


async def test_a_cached_and_a_grace_allow_name_the_same_media(platform, clock):
    platform.rights["subscribed"] = True
    assert (await _ask()).job_id == platform.job
    assert (await _ask()).job_id == platform.job  # cached
    platform.billing_up = False
    clock[0] += settings.ENTITLEMENT_CACHE_SECONDS + 1
    assert (await _ask()).job_id == platform.job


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


# ADR-0034: the gateway sends no country when it cannot tell where the viewer is.


@pytest.mark.parametrize("rights", ["subscribed", "purchased"])
async def test_a_hidden_viewer_who_paid_gets_what_the_card_country_licenses(platform, rights):
    platform.rights.update({rights: True, "card_country": "IN"})
    platform.terms.update(is_premium=rights == "subscribed", price_usd=3.99)
    assert (await _ask(None)).allowed
    assert (await _ask(None)).allowed  # from the cache too


async def test_a_known_country_wins_over_the_card(platform):
    platform.rights.update(subscribed=True, card_country="IN")
    assert await _ask("FR") == entitlement.Decision(False, "not_licensed_here")


@pytest.mark.parametrize("card_country", [None, "FR"])
async def test_a_hidden_viewer_without_a_usable_card_gets_no_country(platform, card_country):
    platform.rights.update(subscribed=True, card_country=card_country)
    assert await _ask(None) == entitlement.Decision(False, "not_licensed_here")


@pytest.mark.parametrize("setting", ["ALLOWED_COUNTRIES", "BLOCKED_COUNTRIES"])
async def test_the_card_country_must_be_one_we_serve(platform, monkeypatch, setting):
    monkeypatch.setattr(settings, setting, "GB" if setting == "ALLOWED_COUNTRIES" else "IN")
    platform.rights.update(subscribed=True, card_country="IN")
    assert await _ask(None) == entitlement.Decision(False, "not_licensed_here")
