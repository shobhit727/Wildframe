"""The three classes as they were before the plain ASGI layer: the reference of the harness.

Copied verbatim from packages/sdk/wildframe_observability at a4edf5ab/ad081168. They use
the same metric objects and logger as the services, so only the classes differ.
Never import this from a service.
"""

from __future__ import annotations

import logging
import time
import uuid
from typing import Callable

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response
from wildframe_observability.logging import (
    _sanitize_for_log,
    set_correlation_id,
    set_request_id,
)
from wildframe_observability.metrics import ACTIVE_REQUESTS, REQUEST_COUNT, REQUEST_DURATION
from wildframe_observability.middleware import (
    CORRELATION_ID_HEADER,
    REQUEST_ID_HEADER,
    is_valid_id,
)

logger = logging.getLogger("wildframe_observability.middleware")


class CorrelationMiddleware(BaseHTTPMiddleware):
    """Inject and propagate X-Request-ID and X-Correlation-ID.

    An inbound ID is honoured only when it is well formed (:func:`is_valid_id`);
    otherwise a fresh UUID is generated. At the public edge set
    ``trust_inbound_request_id=False`` so the request ID -- the value a user
    quotes to support -- is always server-generated and cannot be forged or
    collided by a client. Internal services keep the default so the gateway's
    ID flows through unchanged.

    All header values are sanitized before being stored in contextvars
    or echoed in response headers.
    """

    def __init__(
        self,
        app,
        trust_inbound_request_id: bool = True,
        trust_inbound_correlation_id: bool = True,
    ) -> None:
        super().__init__(app)
        self.trust_inbound_request_id = trust_inbound_request_id
        self.trust_inbound_correlation_id = trust_inbound_correlation_id

    async def dispatch(self, request: Request, call_next: Callable) -> Response:
        inbound_req = request.headers.get(REQUEST_ID_HEADER)
        inbound_corr = request.headers.get(CORRELATION_ID_HEADER)
        raw_req_id = (
            inbound_req
            if self.trust_inbound_request_id and is_valid_id(inbound_req)
            else str(uuid.uuid4())
        )
        raw_corr_id = (
            inbound_corr
            if self.trust_inbound_correlation_id and is_valid_id(inbound_corr)
            else str(uuid.uuid4())
        )

        # Sanitize header values to prevent log injection via headers.
        req_id = _sanitize_for_log(raw_req_id)
        corr_id = _sanitize_for_log(raw_corr_id)

        # Store in contextvars for downstream log correlation.
        set_request_id(req_id)
        set_correlation_id(corr_id)

        # Process the request.
        response = await call_next(request)

        # Propagate IDs in response headers (sanitized versions).
        response.headers[REQUEST_ID_HEADER] = req_id
        response.headers[CORRELATION_ID_HEADER] = corr_id
        return response  # type: ignore[no-any-return]


class RequestLoggingMiddleware(BaseHTTPMiddleware):
    """Log every request with structured fields: method, path, status, duration.

    Usage::

        app.add_middleware(RequestLoggingMiddleware, service_name="billing")
    """

    def __init__(self, app, service_name: str = "wildframe") -> None:
        super().__init__(app)
        self.service_name = service_name

    async def dispatch(self, request: Request, call_next: Callable) -> Response:
        start = time.monotonic()
        method = request.method
        path = request.url.path

        # Skip logging for health/metrics edges to reduce noise.
        if path in ("/health", "/metrics", "/favicon.ico"):
            return await call_next(request)  # type: ignore[no-any-return]

        response = await call_next(request)

        duration_ms = round((time.monotonic() - start) * 1000, 2)
        logger.info(
            "request completed",
            extra={
                "method": method,
                "path": path,
                "status_code": response.status_code,
                "duration_ms": duration_ms,
                "service_name": self.service_name,
            },
        )
        return response  # type: ignore[no-any-return]


class MetricsMiddleware(BaseHTTPMiddleware):
    """Collect Prometheus metrics for every HTTP request.

    Increments REQUEST_COUNT, observes REQUEST_DURATION, and tracks
    ACTIVE_REQUESTS. Labels include method, endpoint path, status code,
    and service name.
    """

    def __init__(self, app, service_name: str = "wildframe") -> None:
        super().__init__(app)
        self.service_name = service_name

    async def dispatch(self, request: Request, call_next: Callable) -> Response:
        method = (
            request.method
            if request.method
            in {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS", "TRACE", "CONNECT"}
            else "OTHER"
        )
        path = request.url.path

        # Skip metrics for the /metrics endpoint itself to avoid recursion.
        if path == "/metrics":
            return await call_next(request)  # type: ignore[no-any-return]

        ACTIVE_REQUESTS.labels(service=self.service_name).inc()
        start = time.monotonic()

        try:
            response = await call_next(request)
        finally:
            duration = time.monotonic() - start
            ACTIVE_REQUESTS.labels(service=self.service_name).dec()

            # Routing populates the template only after dispatch. Unmatched paths
            # share one label, never a client-controlled URL segment.
            endpoint = getattr(request.scope.get("route"), "path", "unmatched")

            REQUEST_COUNT.labels(
                method=method,
                endpoint=endpoint,
                status_code=response.status_code if "response" in dir() else 500,
                service=self.service_name,
            ).inc()

            REQUEST_DURATION.labels(
                method=method,
                endpoint=endpoint,
                service=self.service_name,
            ).observe(duration)

        return response  # type: ignore[no-any-return]
