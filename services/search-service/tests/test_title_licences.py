"""Search and trending show only titles licensed in the viewer's country."""

from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from app import licences
from app.api.search_routes import get_search_service
from app.core.settings import settings
from app.main import app
from starlette.testclient import TestClient

HITS = [
    {"id": "11111111-1111-1111-1111-111111111111"},
    {"id": "22222222-2222-2222-2222-222222222222"},
]
URLS = ["/api/v1/search/query?q=movie", "/api/v1/search/trending"]


@pytest.fixture
def client(monkeypatch):
    service = MagicMock()
    service.search = AsyncMock(return_value=MagicMock(results=list(HITS), next_sort=None))
    service.trending = AsyncMock(return_value=list(HITS))
    monkeypatch.setattr(settings, "TITLE_LICENCE_ENFORCEMENT", True)
    app.dependency_overrides[get_search_service] = lambda: service
    yield TestClient(app, base_url="http://localhost")
    app.dependency_overrides.clear()


@pytest.fixture
def catalog(monkeypatch):
    """content-service: only the first hit is licensed, and only in IN."""
    calls = []

    def answer(request):
        calls.append(request.url)
        here = {"IN": [HITS[0]["id"]], "": [HITS[1]["id"]]}  # "": worldwide licences
        ids = here.get(request.url.params["country"], [])
        return httpx.Response(200, json={"available": ids})

    monkeypatch.setattr(licences, "_transport", httpx.MockTransport(answer))
    return calls


def _results(response):
    body = response.json()
    return body.get("results", body.get("trending"))


@pytest.mark.parametrize("url", URLS)
def test_only_titles_licensed_in_the_country_are_returned(client, catalog, url):
    india = client.get(url, headers={"X-Viewer-Country": "IN"})
    assert _results(india) == [HITS[0]]
    assert india.json()["total"] == 1
    assert catalog[0].params.get_list("content_id") == [h["id"] for h in HITS]
    assert _results(client.get(url, headers={"X-Viewer-Country": "US"})) == []


@pytest.mark.parametrize("url", URLS)
def test_an_unknown_country_sees_only_worldwide_titles(client, catalog, url):
    for headers in ({}, {"X-Viewer-Country": "*"}, {"X-Viewer-Country": "XYZ"}):
        assert [r["id"] for r in _results(client.get(url, headers=headers))] == [HITS[1]["id"]]


@pytest.mark.parametrize("url", URLS)
def test_no_answer_from_the_catalog_is_an_error_not_a_full_list(client, monkeypatch, url):
    monkeypatch.setattr(licences, "_transport", httpx.MockTransport(lambda r: httpx.Response(500)))
    assert client.get(url, headers={"X-Viewer-Country": "IN"}).status_code == 503


def test_nothing_changes_while_enforcement_is_off(client, catalog, monkeypatch):
    monkeypatch.setattr(settings, "TITLE_LICENCE_ENFORCEMENT", False)
    assert _results(client.get(URLS[0])) == HITS
    assert catalog == []
