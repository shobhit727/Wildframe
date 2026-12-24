"""A client's trace context is not relayed to backends, which trust it."""

from app.middleware import _STRIP_HEADERS


def test_client_trace_context_is_stripped():
    assert {"traceparent", "tracestate", "baggage"} <= _STRIP_HEADERS
