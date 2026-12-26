"""POST /billing/purchase sells a title only where it is licensed."""

from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from tests._auth_tokens import mint_access_token

from app.api.billing_routes import get_billing_service
from app.core import licence
from app.core.settings import settings
from app.main import create_app


class Content:
    """content-service's availability route: licensed in India only."""

    def __init__(self):
        self.answer = None
        self.asked = []

    def __call__(self, request):
        self.asked.append(request)
        if self.answer is not None:
            return self.answer(request)
        return httpx.Response(200, json={"available": request.url.params["country"] == "IN"})


@pytest.fixture
def content(monkeypatch):
    fake = Content()
    monkeypatch.setattr(settings, "TITLE_LICENCE_ENFORCEMENT", True)
    monkeypatch.setattr(licence, "_transport", httpx.MockTransport(fake))
    return fake


async def _buy(headers):
    """(response, the Stripe double) for one purchase of one title."""
    user, title = uuid4(), uuid4()
    service = MagicMock()
    service._fetch_content_price = AsyncMock(return_value=Decimal("4.99"))
    app = create_app()
    app.dependency_overrides[get_billing_service] = lambda: service
    with patch(
        "app.api.billing_routes.StripeClient.create_tvod_purchase_session",
        return_value={"id": "cs_1", "url": "https://checkout.stripe.com/pay/cs_1"},
    ) as stripe:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
            response = await client.post(
                "/api/v1/billing/purchase",
                headers=[("Authorization", f"Bearer {mint_access_token(user)}"), *headers],
                json={"user_id": str(user), "content_id": str(title)},
            )
    return response, stripe


async def test_a_licensed_country_may_buy(content):
    response, stripe = await _buy([("X-Viewer-Country", "IN")])
    assert response.status_code == 200
    stripe.assert_called_once()
    [asked] = content.asked
    assert asked.url.path.endswith("/availability")
    assert asked.url.params["country"] == "IN"


async def test_an_unlicensed_country_is_refused_before_stripe(content):
    response, stripe = await _buy([("X-Viewer-Country", "US")])
    assert response.status_code == 403
    stripe.assert_not_called()


@pytest.mark.parametrize("country", [None, "", "*", "IND", "1N"])
async def test_an_unknown_country_is_refused_without_asking(content, country):
    content.answer = lambda _: httpx.Response(200, json={"available": True})
    headers = [] if country is None else [("X-Viewer-Country", country)]
    response, stripe = await _buy(headers)
    assert response.status_code == 403
    assert content.asked == []
    stripe.assert_not_called()


def _down(request):
    raise httpx.ConnectError("down", request=request)


@pytest.mark.parametrize(
    "answer",
    [
        _down,
        lambda _: httpx.Response(500),
        lambda _: httpx.Response(200, text="<html>"),
        lambda _: httpx.Response(200, json={}),
        lambda _: httpx.Response(200, json=[]),
    ],
)
async def test_no_usable_answer_refuses_with_503(content, answer):
    content.answer = answer
    response, stripe = await _buy([("X-Viewer-Country", "IN")])
    assert response.status_code == 503
    stripe.assert_not_called()


async def test_enforcement_off_asks_nothing(content, monkeypatch):
    monkeypatch.setattr(settings, "TITLE_LICENCE_ENFORCEMENT", False)
    response, stripe = await _buy([])
    assert response.status_code == 200
    assert content.asked == []
    stripe.assert_called_once()
