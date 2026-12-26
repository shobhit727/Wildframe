"""Services that read the catalogue for themselves ask for all of it.

Without this header content-service treats the caller as a viewer in an unknown
country, and title licence enforcement would hide titles from indexing, pricing,
ownership checks and playback lookups.
"""

from pathlib import Path

import pytest

SERVICES = Path(__file__).resolve().parents[2] / "services"


@pytest.mark.parametrize(
    "caller",
    [
        "analytics-service/app/core/content_client.py",
        "billing-service/app/services.py",
        "moderation-service/app/core/content_client.py",
        "recommendation-service/app/services.py",
        "search-service/app/services.py",
        "streaming-service/app/core/catalog.py",
    ],
)
def test_the_caller_asks_for_the_whole_catalogue(caller):
    assert '"X-Viewer-Country": "*"' in (SERVICES / caller).read_text()
