"""Requests are served only for countries on the allowlist."""

from pathlib import Path

import pytest
import yaml
from app.core.settings import Settings, settings
from app.main import create_app
from app.middleware import CountryGateMiddleware
from fastapi import FastAPI, Request
from starlette.testclient import TestClient

EDGE = "x-amzn-waf-viewer-country"
INTERNAL = "x-viewer-country"
LOAD_BALANCER = ("10.0.1.5", 443)
STRANGER = ("203.0.113.9", 5555)


@pytest.fixture(autouse=True)
def production_gate(monkeypatch):
    monkeypatch.setattr(settings, "ALLOWED_COUNTRIES", "IN,US,GB")
    monkeypatch.setattr(settings, "COUNTRY_HEADER", EDGE)
    monkeypatch.setattr(settings, "ALLOW_UNKNOWN_COUNTRY", False)
    monkeypatch.setattr(settings, "TRUST_PROXY", True)
    monkeypatch.setattr(settings, "TRUSTED_PROXIES", "10.0.0.0/16")


def _client(peer=LOAD_BALANCER):
    app = FastAPI()
    app.add_middleware(CountryGateMiddleware)

    @app.api_route("/{path:path}", methods=["GET", "POST"])
    async def echo(request: Request, path: str):
        return {"seen": request.headers.getlist(INTERNAL)}

    return TestClient(app, client=peer)


def test_open_country_is_served_and_passed_on():
    response = _client().get("/content/api/v1/content", headers={EDGE: "IN"})
    assert response.status_code == 200
    assert response.json() == {"seen": ["IN"]}


@pytest.mark.parametrize(
    "path",
    [
        "/auth/api/v1/auth/register",
        "/billing/api/v1/billing/subscribe/1",
        "/streaming/api/v1/playback-sessions",
    ],
)
def test_closed_country_gets_451_with_a_code(path):
    response = _client().post(path, headers={EDGE: "CU"})
    assert response.status_code == 451
    assert response.json()["detail"]["error"] == "country_not_available"


@pytest.mark.parametrize("headers", [{}, {EDGE: ""}, {EDGE: "XX"}, {EDGE: "IN, US"}])
def test_missing_or_unreadable_country_is_refused(headers):
    assert _client().get("/content/api/v1/content", headers=headers).status_code == 451


def test_repeated_country_header_is_refused():
    response = _client().get("/content/api/v1/content", headers=[(EDGE, "IN"), (EDGE, "IN")])
    assert response.status_code == 451


def test_header_from_an_untrusted_peer_is_ignored():
    response = _client(STRANGER).get("/content/api/v1/content", headers={EDGE: "IN"})
    assert response.status_code == 451


def test_forged_internal_header_is_replaced():
    response = _client().get("/x", headers={EDGE: "IN", INTERNAL: "US"})
    assert response.json() == {"seen": ["IN"]}


def test_nothing_is_read_when_no_edge_header_is_configured(monkeypatch):
    monkeypatch.setattr(settings, "COUNTRY_HEADER", "")
    assert _client().get("/x", headers={EDGE: "IN"}).status_code == 451


def test_empty_allowlist_refuses_every_country(monkeypatch):
    monkeypatch.setattr(settings, "ALLOWED_COUNTRIES", "")
    assert _client().get("/x", headers={EDGE: "IN"}).status_code == 451
    assert Settings.model_fields["ALLOWED_COUNTRIES"].default == ""
    assert Settings.model_fields["ALLOW_UNKNOWN_COUNTRY"].default is False


def test_local_development_allows_unknown_but_not_closed_countries(monkeypatch):
    monkeypatch.setattr(settings, "ALLOW_UNKNOWN_COUNTRY", True)
    response = _client().get("/x", headers={INTERNAL: "US"})
    assert response.json() == {"seen": []}
    assert _client().get("/x", headers={EDGE: "CU"}).status_code == 451


@pytest.mark.parametrize(
    "path",
    [
        "/health",
        "/ready",
        "/metrics",
        "/gateway/health",
        "/gateway/ready",
        "/billing/api/v1/billing/webhooks/stripe",
    ],
)
def test_health_checks_and_stripe_webhook_are_not_blocked(path):
    assert _client(STRANGER).post(path).status_code == 200


@pytest.mark.parametrize(
    "path",
    [
        "/billing/api/v1/billing/webhooks/stripe/x",
        "/auth/api/v1/billing/webhooks/stripe",
        "/content/health",
    ],
)
def test_exemptions_are_exact_paths(path):
    assert _client().post(path).status_code == 451


def test_production_refuses_to_allow_unknown_countries():
    with pytest.raises(ValueError, match="ALLOW_UNKNOWN_COUNTRY"):
        Settings(
            ENVIRONMENT="production",
            REDIS_URL="redis://r:6379",
            ALLOW_UNKNOWN_COUNTRY=True,
        )


def test_the_gate_runs_in_the_real_app_and_the_browser_can_read_it():
    client = TestClient(create_app(), client=LOAD_BALANCER)
    origin = settings.CORS_ALLOWED_ORIGINS[0]
    response = client.get("/content/api/v1/content", headers={EDGE: "CU", "origin": origin})
    assert response.status_code == 451
    assert response.headers["access-control-allow-origin"] == origin


def test_the_owner_list_is_the_one_the_chart_ships():
    chart = Path(__file__).resolve().parents[3] / "infrastructure/helm/wildframe"
    gate = yaml.safe_load((chart / "allowed-countries.yaml").read_text())
    countries = [c for region in gate["open_regions"] for c in gate["regions"][region]]
    eu = "AT BE BG HR CY CZ DK EE FI FR DE GR HU IE IT LV LT LU MT NL PL PT RO SK SI ES SE"
    assert sorted(countries) == sorted(["IN", "US", "GB", "AU", *eu.split()])
