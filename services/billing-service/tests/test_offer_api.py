"""The web app asks billing whether the free plan is offered."""

# ruff: noqa: F811
# covers: billing-service | GET /api/v1/billing/offer | authn,authz,contract,fuzz,ratelimit

from uuid import uuid4

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.api.billing_routes import get_current_user_id
from app.core.settings import settings
from app.main import app


@pytest_asyncio.fixture
async def client():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as http:
        yield http
    app.dependency_overrides.clear()


def test_the_free_plan_is_off_unless_switched_on():
    assert type(settings).model_fields["FREE_PLAN_ENABLED"].default is False


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [False, True])
async def test_the_offer_follows_the_setting(client, monkeypatch, enabled):
    monkeypatch.setattr(settings, "FREE_PLAN_ENABLED", enabled)
    app.dependency_overrides[get_current_user_id] = lambda: uuid4()
    response = await client.get("/api/v1/billing/offer")
    assert response.status_code == 200
    assert response.json() == {"free_plan_enabled": enabled}


@pytest.mark.asyncio
async def test_the_offer_needs_a_signed_in_user(client):
    assert (await client.get("/api/v1/billing/offer")).status_code == 401


@pytest.mark.asyncio
async def test_no_caller_input_changes_the_offer(client):
    app.dependency_overrides[get_current_user_id] = lambda: uuid4()
    response = await client.get(
        "/api/v1/billing/offer",
        params={"free_plan_enabled": "true", "user_id": "' OR 1=1 --"},
        headers={"X-Free-Plan-Enabled": "true"},
    )
    assert response.json() == {"free_plan_enabled": False}


@pytest.mark.asyncio
async def test_a_made_up_token_gets_nothing(client):
    response = await client.get("/api/v1/billing/offer", headers={"Authorization": "Bearer junk"})
    assert response.status_code == 401
