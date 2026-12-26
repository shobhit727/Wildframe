"""Test-wide settings."""

import pytest
from app.core.settings import settings


@pytest.fixture(autouse=True)
def _no_load_balancer(monkeypatch):
    """Tests call the app directly, with nothing to name a country.

    This is the switch local development uses; test_country_gate.py turns it off
    to exercise the production behaviour.
    """
    monkeypatch.setattr(settings, "ALLOW_UNKNOWN_COUNTRY", True)
