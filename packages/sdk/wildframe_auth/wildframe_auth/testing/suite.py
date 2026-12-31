"""Defines the shared route-harness tests inside a service's test module."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from wildframe_auth.testing.routes import (
    RouteHarness,
    assert_clean,
)


def install_suite(
    ns: dict[str, Any],
    build: Callable[[], RouteHarness],
    *,
    limit_ctx: Callable | None = None,
) -> RouteHarness:
    """Add test_* functions to ``ns``. ``build`` returns a ready RouteHarness (cached)."""
    h = build()

    def marks(check: str, r: Any) -> list:
        ref = h.policy.known_failures.get(f"{check}:{r.key}")
        return [pytest.mark.xfail(strict=True, reason=ref)] if ref else []

    def params(check: str) -> list:
        return [pytest.param(r, id=r.key, marks=marks(check, r)) for r in h.routes]

    @pytest.fixture
    def harness(monkeypatch: Any):
        with h.session(monkeypatch):
            yield h

    @pytest.mark.parametrize("route", params("authn"))
    def test_authn(route, harness, monkeypatch):
        assert_clean(harness.check_authn(route, monkeypatch))

    @pytest.mark.parametrize(
        "route", [p for p in params("authz") if h.classify(p.values[0]) in ("role", "owner")]
    )
    def test_authz(route, harness):
        assert_clean(harness.check_authz(route))

    @pytest.mark.parametrize("route", params("error"))
    def test_error_shape(route, harness, monkeypatch):
        assert_clean(harness.check_error_shape(route, monkeypatch))

    def test_every_route_is_classified(harness):
        bad = [r.key for r in harness.routes if harness.classify(r) == "UNCLASSIFIED"]
        assert (
            not bad
        ), f"classify these routes (public/roles/owner_exempt/caller_scoped/resource_owned): {bad}"

    def test_no_undeclared_rate_limiter(harness):
        assert (
            harness.undeclared_limiters() == []
        ), "service enforces a limiter the policy does not declare"

    def test_matrix_credit_is_earned(harness):
        """The readiness markers/exemptions in this file match what the harness verifies."""
        import re

        import yaml

        path = Path(ns["__file__"])
        text = path.read_text()
        svc = harness.policy.service
        marks = re.findall(r"^# covers: " + re.escape(svc) + r" \| (.+?) \| (.+)$", text, re.M)
        authz = {m for m, cols in marks if "authz" in cols}
        expected = harness.authz_expected()
        if "*" in authz:
            assert expected == {
                r.key for r in harness.routes
            }, "authz wildcard claims routes that are not verified"
        else:
            assert (
                authz == expected
            ), f"authz markers drifted: add {sorted(expected - authz)}, drop {sorted(authz - expected)}"
        exempt_file = path.resolve().parents[3] / "docs" / "readiness_exempt.yaml"
        listed = {
            e["row"].removeprefix(svc + " "): e["reason"]
            for e in yaml.safe_load(exempt_file.read_text()).get("exempt", [])
            if e["column"] == "authz" and e["row"].startswith(svc + " ")
        }
        want = {
            k: v for k, v in harness.authz_exempt().items() if "*" not in authz and k not in authz
        }
        assert (
            listed == want
        ), f"readiness_exempt.yaml authz entries drifted for {svc}: {sorted(set(want) ^ set(listed))}"

    fns = [
        test_matrix_credit_is_earned,
        harness,
        test_authn,
        test_authz,
        test_error_shape,
        test_every_route_is_classified,
        test_no_undeclared_rate_limiter,
    ]
    if h.policy.rate_limited:

        @pytest.mark.parametrize(
            "route", [r for r in params("ratelimit") if r.values[0].key in h.policy.rate_limited]
        )
        def test_rate_limit(route, harness, monkeypatch):
            assert limit_ctx is not None
            assert_clean(harness.check_rate_limit(route, monkeypatch, limit_ctx))

        fns.append(test_rate_limit)
    for fn in fns:
        ns[fn.__name__ if fn is not harness else "harness"] = fn
    return h
