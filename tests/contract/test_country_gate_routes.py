"""From a closed country only the account routes are open, at both layers.

A route added to any service is closed by default: it stays refused until it is
listed in account_routes.json and in ACCOUNT_MANAGEMENT below.
"""

import json
import re
from pathlib import Path

from scripts.readiness import matrix

REPO = Path(__file__).resolve().parents[2]
ROUTES_FILE = REPO / "services/api-gateway/app/account_routes.json"
ROUTES = json.loads(ROUTES_FILE.read_text())
COUNTRY_TF = (REPO / "infrastructure/terraform/country.tf").read_text()

USER = "11111111-1111-1111-1111-111111111111"
PREFIX = {"auth-service": "auth", "user-service": "users", "api-gateway": None}
ACCOUNT_MANAGEMENT = {
    # sign in and out
    "POST /auth/api/v1/auth/login",
    "POST /auth/api/v1/auth/mfa/login-verify",
    "POST /auth/api/v1/auth/refresh",
    "POST /auth/api/v1/auth/logout",
    "GET /auth/api/v1/auth/me",
    "POST /auth/api/v1/auth/step-up",
    "POST /auth/api/v1/auth/change-password",
    # delete the account and export its data
    "POST /auth/api/v1/auth/account/deletion",
    "GET /auth/api/v1/auth/account/deletion",
    "DELETE /auth/api/v1/auth/account/deletion",
    "POST /auth/api/v1/auth/account/export",
    "GET /auth/api/v1/auth/account/export",
    # see and cancel the subscription
    f"GET /billing/api/v1/billing/subscription/{USER}",
    f"POST /billing/api/v1/billing/cancel/{USER}",
    # what the account page shows
    f"GET /users/api/v1/profiles/{USER}",
    f"GET /users/api/v1/devices/{USER}",
    f"GET /users/api/v1/preferences/{USER}",
    # legal notices
    "GET /auth/api/v1/privacy/notices/current",
    f"GET /auth/api/v1/privacy/notices/{USER}/{USER}/{USER}",
}


def _open(request: str) -> bool:
    """The match both layers apply: exact method, anchored pattern on the path."""
    method, path = request.split(" ", 1)
    return any(r["method"] == method and re.search(r["path"], path) for r in ROUTES)


def _backend_requests():
    """Every route of every service, as a client would call it through the gateway."""
    for service in matrix.services():
        prefix = PREFIX.get(service, service.removesuffix("-service"))
        if prefix is None:
            continue
        for method, path in matrix.service_routes(service)[0]:
            yield f"{method} /{prefix}{re.sub(r'{[^}]*}', USER, path)}"


def test_every_listed_request_is_open_and_no_other_route_is():
    assert all(_open(r) for r in ACCOUNT_MANAGEMENT)
    backend = set(_backend_requests())
    assert len(backend) > 100
    assert {r for r in backend if _open(r)} <= ACCOUNT_MANAGEMENT
    assert len(ROUTES) == len(ACCOUNT_MANAGEMENT)


def test_a_new_route_is_closed_by_default():
    for new in (
        "GET /billing/api/v1/billing/something-new",
        "POST /auth/api/v1/auth/register",
        f"POST /billing/api/v1/billing/subscribe/{USER}",
        "POST /billing/api/v1/billing/purchase",
        f"PATCH /users/api/v1/profiles/{USER}",
        "GET /content/api/v1/content",
        "GET /auth/api/v1/auth/me/extra",
        "GET /billing/api/v1/billing/subscription/..",
    ):
        assert not _open(new), new


def test_the_edge_applies_the_same_file_as_method_and_path():
    assert "services/api-gateway/app/account_routes.json" in COUNTRY_TF
    rule = COUNTRY_TF.split('name     = "allow-account-${rule.key}"', 1)[1]
    assert "for_each = local.account_routes" in COUNTRY_TF
    assert "and_statement" in rule
    assert "search_string         = rule.value.method" in rule
    assert "regex_string = rule.value.path" in rule
    for route in ROUTES:
        # WAF limits a pattern to 200 characters; anchors keep it an exact match.
        assert len(route["path"]) <= 200
        assert route["path"].startswith("^/")
        assert route["path"].endswith("$")


def test_blocked_countries_are_refused_before_any_account_rule():
    blocked = COUNTRY_TF.split('name     = "block-sanctioned-countries"', 1)[1]
    assert "priority = 3" in blocked.split("action", 1)[0]
    assert "priority = 100 + rule.key" in COUNTRY_TF
    gate = (REPO / "infrastructure/helm/wildframe/allowed-countries.yaml").read_text()
    assert "\nblocked_countries: []\n" in gate
