import pytest
import sys
import os

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app")))


@pytest.fixture(autouse=True)
def catalog_available(monkeypatch):
    """Default: content-service serves every title (no outbound call in unit tests)."""
    from unittest.mock import AsyncMock

    check = AsyncMock(return_value=None)
    monkeypatch.setattr("app.api.routes.ensure_content_available", check)
    return check


@pytest.fixture(autouse=True)
def viewer_entitled(request, monkeypatch):
    """Default: the viewer may play (tests/test_entitlement.py covers the decision)."""
    from unittest.mock import AsyncMock

    if "real_entitlement" in request.keywords:
        return None
    from app.entitlement import Decision

    check = AsyncMock(return_value=Decision(True, "ok"))
    monkeypatch.setattr("app.entitlement.may_play", check)
    return check
