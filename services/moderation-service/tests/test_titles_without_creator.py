"""A title with no recorded creator can still be flagged and taken down."""

from uuid import uuid4

import httpx
import pytest

from app.core import content_client

REAL_CLIENT = httpx.AsyncClient  # conftest replaces it for every test


def _content(monkeypatch, status, body):
    client = REAL_CLIENT(
        transport=httpx.MockTransport(lambda r: httpx.Response(status, json=body)),
        base_url="http://content",
    )
    monkeypatch.setattr(content_client, "get_content_client", lambda: client)


async def test_title_without_creator_resolves_to_none(monkeypatch):
    _content(monkeypatch, 200, {"creator_id": None})

    assert await content_client.resolve_content_owner(uuid4()) is None


async def test_missing_title_is_not_found(monkeypatch):
    _content(monkeypatch, 404, {})

    with pytest.raises(content_client.ContentNotFoundError):
        await content_client.resolve_content_owner(uuid4())
