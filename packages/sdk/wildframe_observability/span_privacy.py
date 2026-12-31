"""Keep user data out of exported spans, and outsiders out of trace decisions.

Imported lazily by :mod:`wildframe_observability.wire`: needs ``opentelemetry-sdk``.

* :class:`RedactingSpanExporter` drops URL, client address and user agent
  attributes (the route template, ``http.route``, is kept), and exception
  messages, stack traces and status text (the exception type is kept).
* :class:`EdgePropagator` ignores trace context on inbound HTTP requests, so a
  public caller can neither pick our trace ID nor force sampling.
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from opentelemetry.context import Context
from opentelemetry.propagators.textmap import TextMapPropagator
from opentelemetry.sdk.trace import Event, ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
from opentelemetry.trace import SpanKind, Status

_DROPPED = frozenset(
    {
        # URLs and query strings (old and new semantic conventions)
        "http.url",
        "http.target",
        "url.full",
        "url.path",
        "url.query",
        # the Host header, chosen by the client
        "http.host",
        "http.server_name",
        "net.host.name",
        # client address and fingerprint
        "net.peer.ip",
        "net.peer.port",
        "net.sock.peer.addr",
        "network.peer.address",
        "network.peer.port",
        "client.address",
        "client.port",
        "http.client_ip",
        "http.user_agent",
        "user_agent.original",
    }
)

# Exception text quotes SQL parameters, URLs and input; only the type is kept.
_EXCEPTION_TEXT = frozenset({"exception.message", "exception.stacktrace"})


def _scrub(attributes: Mapping[str, Any] | None, dropped: frozenset[str]) -> dict[str, Any]:
    return {key: value for key, value in (attributes or {}).items() if key not in dropped}


def _redact(span: ReadableSpan) -> ReadableSpan:
    """Return a copy of the span without sensitive attributes: exception text always, and the host
    name on server spans."""
    dropped = _DROPPED
    if span.kind == SpanKind.SERVER:
        dropped = dropped | {"server.address"}  # the client's Host header
    return ReadableSpan(
        name=span.name,
        context=span.context,
        parent=span.parent,
        resource=span.resource,
        attributes=_scrub(span.attributes, dropped),
        events=[
            Event(e.name, _scrub(e.attributes, _DROPPED | _EXCEPTION_TEXT), e.timestamp)
            for e in span.events
        ],
        links=span.links,
        kind=span.kind,
        status=Status(span.status.status_code),
        start_time=span.start_time,
        end_time=span.end_time,
        instrumentation_scope=span.instrumentation_scope,
    )


class RedactingSpanExporter(SpanExporter):
    """Redact every span before the wrapped exporter sees it."""

    def __init__(self, inner: SpanExporter) -> None:
        self._inner = inner

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        return self._inner.export([_redact(span) for span in spans])

    def shutdown(self) -> None:
        self._inner.shutdown()

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return self._inner.force_flush(timeout_millis)


class EdgePropagator(TextMapPropagator):
    """Propagator for the public edge: inject as usual, never trust HTTP input.

    The ASGI instrumentation extracts from the request scope; Kafka headers
    (internal) are still honoured.
    """

    def __init__(self, inner: TextMapPropagator) -> None:
        self._inner = inner

    def extract(self, carrier, context=None, *args, **kwargs) -> Context:
        if isinstance(carrier, dict) and carrier.get("type") in ("http", "websocket"):
            return Context() if context is None else context
        return self._inner.extract(carrier, context, *args, **kwargs)

    def inject(self, carrier, context=None, *args, **kwargs) -> None:
        self._inner.inject(carrier, context, *args, **kwargs)

    @property
    def fields(self) -> set[str]:
        return self._inner.fields
