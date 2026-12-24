"""Exported spans carry no URLs or client addresses; the edge ignores traceparent."""

import asyncio

import httpx
import pytest
from fastapi import FastAPI
from opentelemetry import propagate, trace
from opentelemetry.exporter.otlp.proto.grpc import trace_exporter
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import SpanKind
from wildframe_observability.wire import wire_observability

CLIENT_TRACE_ID = "0af7651916cd43dd8448eb211c80319c"
HEADERS = {
    "traceparent": f"00-{CLIENT_TRACE_ID}-b7ad6b7169203331-01",
    "user-agent": "agent-secret",
    "host": "host-secret.example",
}
SECRETS = ("alice", "sig-secret", "203.0.113.7", "agent-secret", "segment-77", "host-secret")


@pytest.fixture
def traced(monkeypatch):
    """Build an app exactly as a service does, exporting to memory."""
    previous = propagate.get_global_textmap()
    providers = []
    monkeypatch.setenv("JAEGER_ENABLED", "true")
    monkeypatch.setattr(trace, "set_tracer_provider", providers.append)

    def build(**kwargs):
        exporter = InMemorySpanExporter()
        monkeypatch.setattr(trace_exporter, "OTLPSpanExporter", lambda: exporter)
        app = FastAPI()

        @app.get("/play/{segment}")
        async def play(segment: str):
            return {}

        @app.get("/boom")
        async def boom():
            raise RuntimeError("alice for url 'http://x/reset/sig-secret'")

        wire_observability(app, "svc", register_metrics=False, **kwargs)

        def get(url):
            async def call():
                transport = httpx.ASGITransport(app, client=("203.0.113.7", 4242))
                async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
                    await c.get(url, headers=HEADERS)

            try:
                asyncio.run(call())
            except RuntimeError:
                pass
            providers[-1].force_flush()
            return exporter.get_finished_spans()

        return get

    yield build
    propagate.set_global_textmap(previous)


def _everything(spans) -> str:
    return " ".join(
        f"{s.name} {dict(s.attributes)} {s.status.description} "
        f"{[dict(e.attributes) for e in s.events]}"
        for s in spans
    )


def _server(spans):
    return next(s for s in spans if s.kind == SpanKind.SERVER)


def test_spans_keep_the_route_template_and_no_user_data(traced):
    spans = traced()("/play/segment-77?q=alice@example.com&signature=sig-secret")
    assert _server(spans).attributes["http.route"] == "/play/{segment}"
    text = _everything(spans)
    for secret in SECRETS:
        assert secret not in text


def test_exception_events_keep_the_type_only(traced):
    spans = traced()("/boom")
    events = [e for s in spans for e in s.events if e.name == "exception"]
    assert events
    for event in events:
        assert event.attributes["exception.type"] == "RuntimeError"
        assert not {"exception.message", "exception.stacktrace"} & set(event.attributes)
    assert all(s.status.description is None for s in spans)
    for secret in SECRETS:
        assert secret not in _everything(spans)


def test_public_edge_starts_its_own_trace(traced):
    server = _server(traced(trust_inbound_request_id=False)("/play/a"))
    assert format(server.context.trace_id, "032x") != CLIENT_TRACE_ID
    assert server.parent is None


def test_internal_service_continues_the_callers_trace(traced):
    server = _server(traced()("/play/a"))
    assert format(server.context.trace_id, "032x") == CLIENT_TRACE_ID
