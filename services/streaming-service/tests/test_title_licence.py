"""The territory check playback calls before starting or signing anything."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import pytest
from app.core import licence
from fastapi import HTTPException

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def _catalog(monkeypatch, status=200, body=None, seen=None):
    def answer(request):
        if seen is not None:
            seen.append(request.url)
        return httpx.Response(status, json=body or {"available": False, "available_until": None})

    monkeypatch.setattr(licence, "_transport", httpx.MockTransport(answer))


async def test_asks_the_catalog_about_this_title_and_country(monkeypatch):
    seen, title = [], uuid4()
    _catalog(monkeypatch, body={"available": True, "available_until": None}, seen=seen)
    decision = await licence.check_title_licence(title, "IN")
    assert decision.allowed
    assert decision.ends_at is None
    assert seen[0].path == f"/api/v1/content/{title}/availability"
    assert seen[0].params["country"] == "IN"


@pytest.mark.parametrize("country", [None, "", "IND"])
async def test_an_unknown_country_is_passed_on_as_no_country(monkeypatch, country):
    seen = []
    _catalog(monkeypatch, seen=seen)
    assert not (await licence.check_title_licence(uuid4(), country)).allowed
    assert "country" not in seen[0].params


@pytest.mark.parametrize("status", [404, 500])
async def test_no_answer_never_means_allowed(monkeypatch, status):
    _catalog(monkeypatch, status=status, body={"detail": "x"})
    with pytest.raises(HTTPException) as refused:
        await licence.check_title_licence(uuid4(), "IN")
    assert refused.value.status_code == 503


async def test_a_signed_url_never_outlives_the_licence(monkeypatch):
    end = NOW + timedelta(seconds=90)
    _catalog(monkeypatch, body={"available": True, "available_until": end.isoformat()})
    decision = await licence.check_title_licence(uuid4(), "IN")
    assert decision.url_ttl(3600, now=NOW) == 90
    assert decision.url_ttl(60, now=NOW) == 60
    # Ended between the check and the signing.
    assert decision.url_ttl(3600, now=end + timedelta(seconds=1)) == 0
    assert licence.LicenceDecision(allowed=True).url_ttl(3600) == 3600
    assert licence.LicenceDecision(allowed=False).url_ttl(3600) == 0
