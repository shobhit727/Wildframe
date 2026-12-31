"""Shared test setup. Before the tests run, it puts small stand-ins for the wildframe_compliance
modules into sys.modules (only where they are not loaded yet). Before each test it resets the
catalog client."""

import pytest
import types
import sys
import enum

sys.modules.setdefault("wildframe_compliance", types.SimpleNamespace())

sys.modules.setdefault(
    "wildframe_compliance.jurisdiction",
    types.SimpleNamespace(
        Jurisdiction=enum.Enum("Jurisdiction", {"GLOBAL": 0, "EU": 1, "US": 2, "IN": 3})
    ),
)

sys.modules.setdefault(
    "wildframe_compliance.settings",
    types.SimpleNamespace(ComplianceSettingsMixin=type("ComplianceSettingsMixin", (object,), {})),
)

# def mock_redis_cache():
#     """Mock Redis cache functions for all tests to avoid cross-test interference."""
#     with patch("app.services._cache_get", new=AsyncMock(return_value=None)):
#         with patch("app.services._cache_set", new=AsyncMock()):
#             with patch("app.services._cache_invalidate", new=AsyncMock()):
#                 yield


@pytest.fixture(autouse=True)
def reset_catalog_client():
    """Reset the global catalog client between tests."""
    import app.services as services_module

    original = services_module._catalog_client
    services_module._catalog_client = None
    yield
    services_module._catalog_client = original
