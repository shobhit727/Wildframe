"""The calls to the internal routes, through a real httpx transport."""

from functools import partial
from uuid import uuid4

import httpx
import pytest

from app.core import clients
from app.core.enforcement import EnforcementError
from app.core.settings import settings

# Kept before the autouse fixture in conftest replaces httpx.AsyncClient.
RealClient = httpx.AsyncClient


def answer(monkeypatch, handler):
    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(httpx, "AsyncClient", partial(RealClient, transport=transport))


@pytest.mark.parametrize(("held", "method"), [(True, "PUT"), (False, "DELETE")])
async def test_a_hold_call_carries_the_token(monkeypatch, held, method):
    seen = []
    answer(monkeypatch, lambda r: seen.append(r) or httpx.Response(200))
    monkeypatch.setattr(settings, "CONTENT_INTERNAL_TOKEN", "t0ken")
    title, hold = uuid4(), uuid4()
    await clients.set_hold(title, hold, held)
    (request,) = seen
    assert request.method == method
    assert request.url.path == f"/api/v1/internal/titles/{title}/holds/{hold}"
    assert request.headers["X-Internal-Token"] == "t0ken"


@pytest.mark.parametrize(
    ("held", "status", "body", "fails"),
    [
        (True, 404, {"detail": "Content not found"}, True),
        (True, 401, {}, True),
        (False, 404, {"detail": "Not Found"}, True),
        (False, 404, {"detail": "No such hold"}, False),
    ],
)
async def test_only_a_hold_that_was_never_placed_is_ignored(monkeypatch, held, status, body, fails):
    answer(monkeypatch, lambda r: httpx.Response(status, json=body))
    if fails:
        with pytest.raises(EnforcementError):
            await clients.set_hold(uuid4(), uuid4(), held)
    else:
        await clients.set_hold(uuid4(), uuid4(), held)


@pytest.mark.parametrize("status", [200, 503])
async def test_a_message_is_sent_or_kept(monkeypatch, status):
    answer(monkeypatch, lambda r: httpx.Response(status))
    assert await clients.send_message({}) is (status == 200)


async def test_a_timeout_keeps_the_message(monkeypatch):
    def slow(request):
        raise httpx.ReadTimeout("slow", request=request)

    answer(monkeypatch, slow)
    assert await clients.send_message({}) is False
