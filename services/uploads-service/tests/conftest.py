"""Shared fixtures: route tests run as a contracted creator unless they say otherwise."""

import pytest

from app.core import creator_access


@pytest.fixture(autouse=True)
def _contracted_creator(monkeypatch):
    async def allowed(authorization: str) -> bool:
        return True

    monkeypatch.setattr(creator_access, "fetch_creator_access", allowed)
