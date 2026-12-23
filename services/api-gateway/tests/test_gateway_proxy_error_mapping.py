"""Proxy error mapping through the REAL gateway app (#801).

Every test here drives ``create_app()`` over ASGI and lets the real
``BodyLimitMiddleware``, the real proxy route and a real ``httpx.AsyncClient``
do their work. Only the far end of the proxy hop is replaced (a tiny ASGI stub,
or a transport that raises), because that is the external boundary.

Why this file exists: ``test_stream_exceeds_limit_returns_413`` in
``test_body_streaming.py`` calls ``BodyLimitMiddleware.dispatch()`` directly
with a hand-made ``call_next``. That never reaches ``proxy_request``, so it
could not see the route's ``except Exception`` turn the over-limit error into a
502, nor Starlette's receive wrapper choke on an empty terminal chunk. It is
kept (it pins the middleware's own mapping); these tests pin the behaviour a
client actually sees.

The ASGI client below delivers the body the way uvicorn does: one message per
chunk and a final ``b"", more_body=False`` message. That final empty message
is what a body-less POST consists of.

Red/green: against ``origin/main`` (fix reverted) 8 of the 10 cases fail with
502: chunked 413, cumulative 413, the under-limit chunked body, both body-less
POSTs, both 504 timeout cases (a POST's body read fails first, so a timeout was
reported as 502) and the logging case. The Content-Length 413 and the connect
error 502 pass before and after: they pin behaviour the fix must keep.
"""

import httpx
import pytest

import app.main as main
from app.core.settings import settings
from app.main import create_app
import app.api.gateway_routes as gateway_routes

LIMIT = 1024
LOGOUT = "/auth/api/v1/auth/logout"


class _Upstream:
    """ASGI stub standing in for auth-service; records what it was sent."""

    def __init__(self, status: int = 204):
        self.status = status
        self.calls: list[dict] = []

    async def __call__(self, scope, receive, send):
        body = b""
        while True:
            message = await receive()
            body += message.get("body", b"")
            if not message.get("more_body"):
                break
        self.calls.append(
            {
                "method": scope["method"],
                "path": scope["path"],
                "body": body,
                "headers": {k.decode(): v.decode() for k, v in scope["headers"]},
            }
        )
        await send({"type": "http.response.start", "status": self.status, "headers": []})
        await send({"type": "http.response.body", "body": b""})


async def _chunks(count: int, size: int):
    for _ in range(count):
        yield b"x" * size


@pytest.fixture
async def gateway(monkeypatch):
    """(client, upstream) over a fresh real app with a 1 KiB request budget."""
    monkeypatch.setattr(settings, "MAX_REQUEST_BODY_SIZE", LIMIT)
    app = create_app()
    upstream = _Upstream()
    shared = httpx.AsyncClient(transport=httpx.ASGITransport(app=upstream), base_url="http://up")
    async with app.router.lifespan_context(app):
        monkeypatch.setattr(main, "rate_limiter", None)  # no Redis in unit tests
        monkeypatch.setattr(gateway_routes, "get_shared_client", lambda: shared)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            yield client, upstream, monkeypatch
    await shared.aclose()


async def test_oversized_chunked_body_is_413_not_502(gateway):
    client, upstream, _ = gateway

    resp = await client.post(LOGOUT, content=_chunks(64, 1024))  # 64 KiB, no Content-Length

    assert resp.status_code == 413, resp.text
    assert resp.json()["detail"]["error"] == "Request body too large"


async def test_limit_is_cumulative_across_chunks(gateway):
    """Each message is under the budget; their sum is not. 128 x 64 B = 8 KiB."""
    client, upstream, _ = gateway

    resp = await client.post(LOGOUT, content=_chunks(128, 64))

    assert resp.status_code == 413, resp.text


async def test_under_limit_chunked_body_is_forwarded_intact(gateway):
    client, upstream, _ = gateway

    resp = await client.post(LOGOUT, content=_chunks(4, 100))  # 400 B chunked

    assert resp.status_code == 204, resp.text
    assert len(upstream.calls) == 1
    assert upstream.calls[0]["body"] == b"x" * 400


async def test_content_length_oversized_body_still_413(gateway):
    client, upstream, _ = gateway

    resp = await client.post(LOGOUT, content=b"x" * (LIMIT * 4))

    assert resp.status_code == 413
    assert upstream.calls == []


@pytest.mark.parametrize("headers", [{}, {"content-length": "0"}], ids=["no-CL", "CL0"])
async def test_bodyless_post_is_forwarded(gateway, headers):
    """POST /auth/logout with no body: the upstream's 204 must come back."""
    client, upstream, _ = gateway

    resp = await client.post(LOGOUT, headers=headers)

    assert resp.status_code == 204, resp.text
    assert len(upstream.calls) == 1
    assert upstream.calls[0]["method"] == "POST"
    assert upstream.calls[0]["path"] == "/api/v1/auth/logout"
    assert upstream.calls[0]["body"] == b""


@pytest.mark.parametrize(
    ("error", "status", "label"),
    [
        (httpx.ConnectError("refused"), 502, "Bad gateway"),
        (httpx.ConnectTimeout("slow connect"), 504, "Service timeout"),
        (httpx.ReadTimeout("slow read"), 504, "Service timeout"),
    ],
)
async def test_upstream_connect_and_timeout_errors_map_to_502_504(gateway, error, status, label):
    client, upstream, monkeypatch = gateway

    def _boom(request: httpx.Request) -> httpx.Response:
        raise error

    broken = httpx.AsyncClient(transport=httpx.MockTransport(_boom), base_url="http://up")
    monkeypatch.setattr(gateway_routes, "get_shared_client", lambda: broken)

    resp = await client.post(LOGOUT, content=b"{}")

    assert resp.status_code == status, resp.text
    assert resp.json()["detail"]["error"] == label
    await broken.aclose()


async def test_over_limit_is_logged_with_the_request_context(gateway, caplog):
    client, upstream, _ = gateway
    caplog.set_level("WARNING", logger="app.api.gateway_routes")

    resp = await client.post(LOGOUT, content=_chunks(64, 1024), headers={"x-request-id": "rid-801"})

    assert resp.status_code == 413
    records = [r for r in caplog.records if r.name == "app.api.gateway_routes"]
    assert any("oversized request body" in r.getMessage() for r in records), "413 was silent"
