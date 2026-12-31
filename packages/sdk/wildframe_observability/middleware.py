"""FastAPI middleware for correlation IDs and request logging.

CorrelationMiddleware:
  - Reads or generates X-Request-ID and X-Correlation-ID headers
  - Stores them in contextvars so all log lines in a request are correlated
  - Adds them to the response headers

RequestLoggingMiddleware:
  - Logs every request with method, path, status_code, duration_ms
  - Uses structured JSON logging via the shared setup_logging

Security: all header values used in correlation IDs are sanitized via
:func:`wildframe_observability.logging._sanitize_for_log` to prevent
log-injection attacks (CRLF, ANSI escapes, control chars).
"""

from __future__ import annotations

import logging
import re
import time
import uuid
from typing import Callable

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

from wildframe_observability.logging import (
    set_correlation_id,
    set_request_id,
    _sanitize_for_log,
)

logger = logging.getLogger(__name__)

# Header names (lowercase for case-insensitive matching).
REQUEST_ID_HEADER = "x-request-id"
CORRELATION_ID_HEADER = "x-correlation-id"


# A well-formed ID is 1-64 chars of [A-Za-z0-9._-] starting alphanumeric. That
# admits UUIDs, ULIDs and typical load-balancer IDs, and rejects whitespace,
# control characters, quotes and anything long enough to bloat logs (#06).
_VALID_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def is_valid_id(value: str | None) -> bool:
    """Return True when ``value`` is an acceptable inbound request/correlation ID."""
    return bool(value) and _VALID_ID.fullmatch(value or "") is not None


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
        """Set whether an ID sent by the client is kept (True) or always replaced by a new one
        (False)."""
        super().__init__(app)
        self.trust_inbound_request_id = trust_inbound_request_id
        self.trust_inbound_correlation_id = trust_inbound_correlation_id

    async def dispatch(self, request: Request, call_next: Callable) -> Response:
        """Pick the request and correlation IDs for this request, store them for the logs, and send
        them back in the response."""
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
        """Run the request and write one log line with its method, path, status and duration. Health
        and metrics paths are not logged."""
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
