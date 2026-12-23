"""Keep user data out of exported spans, and outsiders out of trace decisions.

Imported lazily by :mod:`wildframe_observability.wire`: needs ``opentelemetry-sdk``.

* :class:`RedactingSpanExporter` drops URL, client address and user agent
  attributes (the route template, ``http.route``, is kept) and cuts query
  strings out of exception messages and stack traces.
* :class:`EdgePropagator` ignores trace context on inbound HTTP requests, so a
  public caller can neither pick our trace ID nor force sampling.
"""

from __future__ import annotations

import re
from typing import Any, Mapping, Sequence

from opentelemetry.context import Context
from opentelemetry.propagators.textmap import TextMapPropagator
from opentelemetry.sdk.trace import Event, ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
from opentelemetry.trace import Status

_DROPPED = frozenset(
    {
        # URLs and query strings (old and new semantic conventions)
        "http.url",
        "http.target",
        "url.full",
        "url.path",
        "url.query",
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

_QUERY = re.compile(r"\?[^\s'\"<>]+")


def _scrub(attributes: Mapping[str, Any] | None) -> dict[str, Any]:
    return {
        key: _QUERY.sub("", value) if isinstance(value, str) else value
        for key, value in (attributes or {}).items()
        if key not in _DROPPED
    }


def _redact(span: ReadableSpan) -> ReadableSpan:
    status = span.status
    if status.description:
        status = Status(status.status_code, _QUERY.sub("", status.description))
    return ReadableSpan(
        name=span.name,
        context=span.context,
        parent=span.parent,
        resource=span.resource,
        attributes=_scrub(span.attributes),
        events=[Event(e.name, _scrub(e.attributes), e.timestamp) for e in span.events],
        links=span.links,
        kind=span.kind,
        status=status,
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
