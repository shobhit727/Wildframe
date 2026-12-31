"""
Main FastAPI application for Auth Service.
Entry point with lifespan management, middleware, and route configuration.

Auth-service handles sign-in, sessions, tokens, MFA, privacy notices and consent. The routes for
age checks and data-request checks exist as code but are not connected yet. It keeps its data in
PostgreSQL and uses Redis for the logout list and rate limits. On start it checks the database,
then runs two background tasks: a Kafka consumer that applies user moderation events (such as
suspensions) and a loop that refills the Redis logout list. /metrics needs a token in production.
"""

import logging
from collections.abc import AsyncGenerator, Sequence
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime
from typing import Any

from app.core.database import DatabaseManager
from app.core.logging import set_correlation_id, set_request_id, setup_logging
from app.core.settings import settings
from app.schemas import ErrorResponse, HealthCheckResponse
from fastapi import FastAPI, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import JSONResponse
from starlette.types import Message
from wildframe_observability.logging import get_correlation_id as sdk_correlation_id
from wildframe_observability.logging import get_request_id as sdk_request_id
from wildframe_observability.wire import wire_observability

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator:
    """Manage FastAPI application lifespan.

    Handles startup and shutdown events:
    - Initialize logging
    - Setup observability (tracing, metrics)
    - Perform health checks
    - Graceful shutdown

    Args:
        app: FastAPI application instance

    Yields:
        Control back to FastAPI
    """
    # Startup
    logger.info(f"Starting {settings.SERVICE_NAME} v{settings.SERVICE_VERSION}")
    logger.info(f"Environment: {settings.ENVIRONMENT}")

    # Initialize logging
    setup_logging()

    # Verify database connectivity
    db_healthy = await DatabaseManager.health_check()
    if not db_healthy:
        logger.error("Database health check failed")
        raise RuntimeError("Database is not healthy on startup")

    logger.info("All startup checks passed")

    # Consume user.moderated events so suspensions/bans are enforced at the
    # login boundary (admin-service publishes; this applies is_active).
    import asyncio

    from app.core.event_consumer import run_user_moderation_consumer

    consumer_task = asyncio.create_task(
        run_user_moderation_consumer(DatabaseManager.get_session_factory())
    )

    from app.core.revocation_refill import run_revocation_refill

    refill_task = asyncio.create_task(run_revocation_refill(DatabaseManager.get_session_factory()))

    yield

    # Wait for it: cancelling alone would leave its database connection open.
    refill_task.cancel()
    with suppress(asyncio.CancelledError):
        await refill_task
    consumer_task.cancel()
    logger.info(f"Shutting down {settings.SERVICE_NAME}")

    # Shutdown
    logger.info(f"Shutting down {settings.SERVICE_NAME}")

    # Close database connections
    await DatabaseManager.close()

    logger.info("Shutdown complete")


def create_app() -> FastAPI:
    """Create and configure FastAPI application.

    Returns:
        FastAPI: Configured application instance
    """
    app = FastAPI(
        title=settings.SERVICE_NAME,
        version=settings.SERVICE_VERSION,
        description="Authentication and authorization service",
        lifespan=lifespan,
        docs_url=None if settings.ENVIRONMENT == "production" else "/docs",
        redoc_url=None if settings.ENVIRONMENT == "production" else "/redoc",
        openapi_url=None if settings.ENVIRONMENT == "production" else "/openapi.json",
    )

    # Configure CORS
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.CORS_ALLOWED_ORIGINS,
        allow_credentials=settings.CORS_ALLOW_CREDENTIALS,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # Trusted host middleware — wildcard outside production so LAN-IP access
    # (e.g. containerized browsers hitting http://<host-ip>:8080) works in
    # dev; production pins the real hostnames via TRUSTED_HOSTS.
    trusted = (
        ["*"]
        if settings.ENVIRONMENT != "production"
        else getattr(settings, "TRUSTED_HOSTS", ["localhost", "*.wildframe.com"])
    )
    app.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=trusted,
    )

    # Custom middleware for request tracing
    @app.middleware("http")
    async def add_request_context(request: Request, call_next):
        """Add request context for tracing and logging.

        Args:
            request: Incoming request
            call_next: Next middleware/endpoint

        Returns:
            Response with added headers
        """
        # Extract or generate correlation ID
        # The SDK CorrelationMiddleware (outermost) already validated or
        # generated both IDs; reuse them so this service's logs, response
        # headers and the gateway's logs all show the same request ID.
        correlation_id = set_correlation_id(
            sdk_correlation_id() or request.headers.get("X-Correlation-ID") or None
        )

        # Generate request ID
        request_id = set_request_id(sdk_request_id() or None)

        # Add to response headers
        request.state.correlation_id = correlation_id
        request.state.request_id = request_id

        response = await call_next(request)
        response.headers["X-Correlation-ID"] = correlation_id
        response.headers["X-Request-ID"] = request_id
        return response

    def _serializable_errors(errors: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
        """Sanitize Pydantic error entries so JSON responses never carry
        non-serializable objects.

        Pydantic puts the offending value in ``input`` and the failing
        constraint in ``ctx``. Either can be arbitrary objects -- notably
        ``input`` holds the raw request body (bytes) whenever a client sends a
        body that cannot be parsed into the expected model, e.g. a JSON body
        without ``Content-Type: application/json``. Sanitizing only ``ctx``
        meant ``json.dumps`` raised inside the handler and turned the intended
        422 into a 500.
        """
        json_safe = (str, int, float, bool, type(None))

        def coerce(value: Any) -> Any:
            return value if isinstance(value, json_safe) else str(value)

        cleaned: list[dict[str, Any]] = []
        for error in errors:
            error = dict(error)
            if "input" in error:
                error["input"] = coerce(error["input"])
            ctx = error.get("ctx")
            if isinstance(ctx, dict):
                error["ctx"] = {key: coerce(value) for key, value in ctx.items()}
            cleaned.append(error)
        return cleaned

    # Global exception handler for validation errors
    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(request: Request, exc: RequestValidationError):
        """Handle request validation errors.

        Args:
            request: The request
            exc: The validation error

        Returns:
            JSONResponse: Error response
        """
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            content=ErrorResponse(
                error="VALIDATION_ERROR",
                message="Request validation failed",
                details={"errors": _serializable_errors(exc.errors())},
            ).model_dump(),
        )

    # Health check endpoint
    @app.get("/health", tags=["Health"], response_model=HealthCheckResponse)
    async def health_check() -> HealthCheckResponse:
        """Health check endpoint.

        Returns:
            HealthCheckResponse: Service health status
        """
        db_health = await DatabaseManager.health_check()

        return HealthCheckResponse(
            status="healthy" if db_health else "unhealthy",
            service=settings.SERVICE_NAME,
            version=settings.SERVICE_VERSION,
            timestamp=datetime.now(UTC),
            checks={
                "database": {
                    "status": "healthy" if db_health else "unhealthy",
                },
            },
        )

    # Ready check endpoint (for Kubernetes)
    @app.get("/ready", tags=["Health"])
    async def readiness_check():
        """Readiness check endpoint for Kubernetes.

        Returns:
            dict: Readiness status
        """
        db_health = await DatabaseManager.health_check()

        if not db_health:
            return JSONResponse(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                content={"status": "not ready", "reason": "database unhealthy"},
            )

        return {"status": "ready"}

    # API root endpoint
    @app.get("/", tags=["Info"])
    async def root():
        """API root information.

        Returns:
            dict: Service information
        """
        return {
            "service": settings.SERVICE_NAME,
            "version": settings.SERVICE_VERSION,
            "environment": settings.ENVIRONMENT,
            "docs": "/docs",
            "openapi": "/openapi.json",
        }

    @app.get("/.well-known/jwks.json", tags=["Auth"])
    async def jwks_endpoint():
        from app.security.jwks import get_jwks

        return get_jwks()

    # Include API routes
    from app.api.routes import router as api_router

    app.include_router(api_router, prefix="/api/v1")

    logger.info(f"FastAPI app created: {settings.SERVICE_NAME} v{settings.SERVICE_VERSION}")

    # Wire observability (structured JSON logs, correlation IDs, Prometheus metrics + /metrics).

    # Request body size cap (#517): reject oversized payloads before parsing.
    MAX_BODY_SIZE = 1048576  # bytes

    def _too_large() -> JSONResponse:
        return JSONResponse(
            content={"detail": "Request body too large"},
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
        )

    # Middleware that refuses request bodies larger than MAX_BODY_SIZE. It checks the Content-Length
    # header first, then counts the bytes as they arrive, so a request without that header is also
    # capped.
    @app.middleware("http")
    async def limit_body_size(request: Request, call_next):
        content_length = request.headers.get("content-length")
        if content_length is not None:
            try:
                if int(content_length) > MAX_BODY_SIZE:
                    return JSONResponse(
                        content={"detail": "Request body too large"},
                        status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                    )
            except ValueError:
                pass

        raw_receive = request._receive
        total = 0
        overflowed = False

        # Reads the request body one chunk at a time and stops with HTTP 413 once the total is over
        # the cap. Reading stops early, so the rest of a large body is never kept in memory.
        async def _bounded_stream() -> AsyncGenerator[bytes, None]:
            nonlocal total, overflowed
            while True:
                message: Message = await raw_receive()
                if message["type"] != "http.request":
                    return
                chunk: bytes = message.get("body", b"")
                total += len(chunk)
                if total > MAX_BODY_SIZE:
                    # Raise to abandon the read immediately -- buffering the rest
                    # is exactly the memory-exhaustion this cap exists to stop.
                    overflowed = True
                    raise HTTPException(
                        status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                        detail="Request body too large",
                    )
                if chunk:
                    yield chunk
                if not message.get("more_body", False):
                    return

        stream = _bounded_stream()

        # Gives the rest of the app the body through the capped stream, in the format the web server
        # expects.
        async def _receive() -> Message:
            try:
                chunk = await anext(stream)
            except StopAsyncIteration:
                return {"type": "http.request", "body": b"", "more_body": False}
            return {"type": "http.request", "body": chunk, "more_body": True}

        request._receive = _receive
        try:
            response = await call_next(request)
        except Exception:
            # #933: raising from the receive channel does not reach the client
            # as a 413. The read happens downstream, inside an anyio task
            # group, so the HTTPException arrives at FastAPI's body parser
            # wrapped in ExceptionGroup(s); `except HTTPException` there does
            # not match, and it substitutes a generic
            # 400 "There was an error parsing the body".
            if not overflowed:
                raise
            return _too_large()

        # The 400 above is turned into a response by the exception middleware,
        # so it usually arrives here rather than as a raise -- and a body under
        # the cap still returns its own response. `overflowed` is the only
        # thing that distinguishes the two: when it is set the downstream result
        # was produced from a body we abandoned mid-stream, so it is not a
        # meaningful answer and must be replaced.
        if overflowed:
            return _too_large()
        return response

    # register_metrics=False: this service registers its own token-gated
    # /metrics below, and the SDK's public route would shadow it.
    wire_observability(
        app,
        service_name=settings.SERVICE_NAME,
        log_level=settings.LOG_LEVEL,
        register_metrics=False,
    )

    # Gate /metrics behind admin token (#469)
    from fastapi import Depends, Header

    # Protects /metrics in production: the request must send the Authorization header Bearer
    # METRICS_TOKEN. In other environments no token is checked.
    async def require_metrics_token(
        authorization: str | None = Header(default=None, alias="Authorization"),
    ) -> None:
        if settings.ENVIRONMENT == "production":
            expected = (
                f"Bearer {settings.METRICS_TOKEN}"
                if hasattr(settings, "METRICS_TOKEN") and settings.METRICS_TOKEN
                else None
            )
            if expected is None or authorization != expected:
                raise HTTPException(status_code=401, detail="Unauthorized")

    @app.get("/metrics", dependencies=[Depends(require_metrics_token)])
    async def gated_metrics():
        from prometheus_client import generate_latest
        from fastapi.responses import Response

        return Response(content=generate_latest(), media_type="text/plain")

    # Opaque 500 handler (#557) — never leak exception internals.
    @app.exception_handler(Exception)
    async def general_exception_handler(request: Request, exc: Exception):
        logger.exception("Unhandled exception: %s", exc)
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"status_code": 500, "message": "Internal server error"},
        )

    return app


# Create application instance
app = create_app()
