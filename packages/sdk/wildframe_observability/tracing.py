"""Trace-context propagation helpers that need only ``opentelemetry-api``.

* :class:`TracingTransport` wraps an httpx transport so every outbound request
  runs in a CLIENT span and carries a W3C ``traceparent`` header. It uses the
  OpenTelemetry API only (already a dependency of this package), so no extra
  instrumentation package or lockfile change is needed. With no tracer provider
  configured the API is a no-op and nothing is injected.
* :func:`kafka_headers` / :func:`context_from_kafka_headers` carry the trace
  context and the correlation/request IDs across Kafka in message headers.
"""

from __future__ import annotations

from typing import Any, Iterable, Sequence

import httpx
from opentelemetry import context as otel_context
from opentelemetry import trace
from opentelemetry.propagate import extract, inject
from opentelemetry.trace import SpanKind, Status, StatusCode

from wildframe_observability.logging import get_correlation_id, get_request_id

_TRACER_NAME = "wildframe_observability.httpx"

CORRELATION_HEADER = "x-correlation-id"
REQUEST_HEADER = "x-request-id"


class TracingTransport(httpx.AsyncBaseTransport):
    """Async httpx transport that traces and propagates context upstream."""

    def __init__(self, inner: httpx.AsyncBaseTransport) -> None:
        self._inner = inner

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        tracer = trace.get_tracer(_TRACER_NAME)
        with tracer.start_as_current_span(
            f"HTTP {request.method}",
            kind=SpanKind.CLIENT,
            attributes={
                "http.request.method": request.method,
                "url.full": _redact_url(request.url),
                "server.address": request.url.host,
            },
        ) as span:
            carrier: dict[str, str] = {}
            inject(carrier)
            for name, value in carrier.items():
                request.headers[name] = value
            try:
                response = await self._inner.handle_async_request(request)
            except Exception as exc:
                span.record_exception(exc)
                span.set_status(Status(StatusCode.ERROR, type(exc).__name__))
                raise
            span.set_attribute("http.response.status_code", response.status_code)
            if response.status_code >= 500:
                span.set_status(Status(StatusCode.ERROR))
            return response

    async def aclose(self) -> None:
        await self._inner.aclose()


def _redact_url(url: httpx.URL) -> str:
    """URL without query string or credentials (both may carry secrets/PII)."""
    return f"{url.scheme}://{url.host}{':' + str(url.port) if url.port else ''}{url.path}"


def kafka_headers() -> list[tuple[str, bytes]]:
    """Headers for an outgoing Kafka message: trace context + correlation IDs."""
    carrier: dict[str, str] = {}
    inject(carrier)
    for name, value in (
        (CORRELATION_HEADER, get_correlation_id()),
        (REQUEST_HEADER, get_request_id()),
    ):
        if value:
            carrier[name] = value
    return [(k, v.encode("utf-8")) for k, v in carrier.items()]


def _headers_to_dict(headers: Iterable[tuple[str, Any]] | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for item in headers or ():
        try:
            k, v = item
        except (TypeError, ValueError):
            continue
        if isinstance(v, (bytes, bytearray)):
            v = bytes(v).decode("utf-8", "replace")
        if isinstance(k, str) and isinstance(v, str):
            out[k.lower()] = v
    return out


def context_from_kafka_headers(
    headers: Sequence[tuple[str, Any]] | None,
) -> tuple[otel_context.Context, dict[str, str]]:
    """Extract (otel context, lower-cased header dict) from consumed headers."""
    as_dict = _headers_to_dict(headers)
    return extract(as_dict), as_dict
