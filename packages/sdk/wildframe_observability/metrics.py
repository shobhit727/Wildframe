"""Prometheus metrics middleware for Wildframe services.

Exposes these metrics (all prefixed with ``http_``):
  - ``http_requests_total``      — Counter, labelled by method/endpoint/status/service
  - ``http_request_duration_seconds`` — Histogram, labelled by method/endpoint/service
  - ``http_active_requests``     — Gauge, labelled by service

Usage::

    from wildframe_observability import MetricsMiddleware

    app.add_middleware(MetricsMiddleware, service_name="billing")

    # Add metrics endpoint:
    @app.get("/metrics")
    async def metrics():
        from prometheus_client import generate_latest
        from fastapi.responses import Response
        return Response(content=generate_latest(), media_type="text/plain")
"""

from __future__ import annotations

import time
from typing import Any
from prometheus_client import Counter, Histogram, Gauge
from starlette.types import ASGIApp, Message, Scope

from wildframe_web import Layer, url_path

# ---------------------------------------------------------------------------
# Metric definitions (shared across all services in-process).
# ---------------------------------------------------------------------------

REQUEST_COUNT = Counter(
    "http_requests_total",
    "Total HTTP requests",
    ["method", "endpoint", "status_code", "service"],
)

REQUEST_DURATION = Histogram(
    "http_request_duration_seconds",
    "HTTP request duration in seconds",
    ["method", "endpoint", "service"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0),
)

ACTIVE_REQUESTS = Gauge(
    "http_active_requests",
    "Currently active HTTP requests",
    ["service"],
)


_METHODS = frozenset(
    {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS", "TRACE", "CONNECT"}
)


class MetricsMiddleware(Layer):
    """Collect Prometheus metrics for every HTTP request.

    Increments REQUEST_COUNT, observes REQUEST_DURATION, and tracks
    ACTIVE_REQUESTS. Labels include method, endpoint path, status code,
    and service name. A request is counted when its response starts.
    """

    def __init__(self, app: ASGIApp, service_name: str = "wildframe") -> None:
        super().__init__(app)
        self.service_name = service_name

    def enter(self, scope: Scope) -> "tuple[str, float] | None":
        method = scope["method"] if scope["method"] in _METHODS else "OTHER"

        # Skip metrics for the /metrics endpoint itself to avoid recursion.
        if url_path(scope) == "/metrics":
            return None

        ACTIVE_REQUESTS.labels(service=self.service_name).inc()
        return method, time.monotonic()

    def response_start(self, state: Any, scope: Scope, message: Message) -> None:
        if state is not None:
            self._record(state, scope, message["status"])

    def failed(self, state: Any, scope: Scope) -> None:
        if state is not None:
            self._record(state, scope, 500)

    def _record(self, state: "tuple[str, float]", scope: Scope, status_code: int) -> None:
        method, start = state
        duration = time.monotonic() - start
        ACTIVE_REQUESTS.labels(service=self.service_name).dec()

        # Routing populates the template only after dispatch. Unmatched paths
        # share one label, never a client-controlled URL segment.
        endpoint = getattr(scope.get("route"), "path", "unmatched")

        REQUEST_COUNT.labels(
            method=method,
            endpoint=endpoint,
            status_code=status_code,
            service=self.service_name,
        ).inc()

        REQUEST_DURATION.labels(
            method=method,
            endpoint=endpoint,
            service=self.service_name,
        ).observe(duration)
