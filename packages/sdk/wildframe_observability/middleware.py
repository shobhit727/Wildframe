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
from typing import Any

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Scope
from wildframe_web import Layer, url_path

from wildframe_observability.logging import (
    set_correlation_id,
    set_request_id,
    _sanitize_for_log,
)

logger = logging.getLogger(__name__)

# Header names (lowercase for case-insensitive matching).
REQUEST_ID_HEADER = "x-request-id"
CORRELATION_ID_HEADER = "x-correlation-id"
_REQUEST_ID_KEY = REQUEST_ID_HEADER.encode("latin-1")
_CORRELATION_ID_KEY = CORRELATION_ID_HEADER.encode("latin-1")


# A well-formed ID is 1-64 chars of [A-Za-z0-9._-] starting alphanumeric. That
# admits UUIDs, ULIDs and typical load-balancer IDs, and rejects whitespace,
# control characters, quotes and anything long enough to bloat logs (#06).
_VALID_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def is_valid_id(value: str | None) -> bool:
    """Return True when ``value`` is an acceptable inbound request/correlation ID."""
    return bool(value) and _VALID_ID.fullmatch(value or "") is not None


def _first_header(headers: "list[tuple[bytes, bytes]]", key: bytes) -> "str | None":
    for name, value in headers:
        if name == key:
            return value.decode("latin-1")
    return None


class CorrelationMiddleware(Layer):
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
        app: ASGIApp,
        trust_inbound_request_id: bool = True,
        trust_inbound_correlation_id: bool = True,
    ) -> None:
        super().__init__(app)
        self.trust_inbound_request_id = trust_inbound_request_id
        self.trust_inbound_correlation_id = trust_inbound_correlation_id

    def enter(self, scope: Scope) -> "tuple[str, str]":
        # A private list, as Starlette's Request.headers leaves it.
        headers = scope["headers"] = list(scope["headers"])
        inbound_req = _first_header(headers, _REQUEST_ID_KEY)
        inbound_corr = _first_header(headers, _CORRELATION_ID_KEY)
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

        # Store in contextvars for downstream log correlation. They stay set
        # after the request: the handler of an unhandled exception reads them.
        set_request_id(req_id)
        set_correlation_id(corr_id)
        return req_id, corr_id

    def response_start(self, state: Any, scope: Scope, message: Message) -> None:
        # Propagate IDs in response headers (sanitized versions).
        response_headers = MutableHeaders(raw=message["headers"])
        response_headers[REQUEST_ID_HEADER], response_headers[CORRELATION_ID_HEADER] = state


class RequestLoggingMiddleware(Layer):
    """Log every request with structured fields: method, path, status, duration.

    The line is written when the response starts.

    Usage::

        app.add_middleware(RequestLoggingMiddleware, service_name="billing")
    """

    def __init__(self, app: ASGIApp, service_name: str = "wildframe") -> None:
        super().__init__(app)
        self.service_name = service_name

    def enter(self, scope: Scope) -> "tuple[float, str, str] | None":
        start = time.monotonic()
        method = scope["method"]
        path = url_path(scope)

        # Skip logging for health/metrics edges to reduce noise.
        if path in ("/health", "/metrics", "/favicon.ico"):
            return None
        return start, method, path

    def response_start(self, state: Any, scope: Scope, message: Message) -> None:
        if state is None:
            return
        start, method, path = state
        duration_ms = round((time.monotonic() - start) * 1000, 2)
        logger.info(
            "request completed",
            extra={
                "method": method,
                "path": path,
                "status_code": message["status"],
                "duration_ms": duration_ms,
                "service_name": self.service_name,
            },
        )
