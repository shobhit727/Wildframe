"""Entry point of the moderation service: builds the FastAPI app and its web endpoints.

It handles reports of content (flags), moderator decisions and creator strikes. The API is in
app/api/moderation_routes.py. The DMCA routes file (app/api/routes/dmca.py) is not mounted here.
In the background, a worker sends pending outbox rows to the event bus every few seconds. It uses
PostgreSQL (DatabaseManager), Kafka when EVENT_PUBLISHER is "kafka", and the content and creators
services through the enforcement calls. Redis is set in the settings but no code uses it.
Change the middleware order with care.
"""

import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, status
from fastapi.responses import JSONResponse
from wildframe_observability.wire import wire_observability

from app.api.moderation_routes import router as moderation_router
from app.core.content_client import close_content_client
from app.core.database import DatabaseManager
from app.core.settings import settings

logger = logging.getLogger(__name__)


async def _drain_outbox_worker() -> None:
    """Publish PENDING transactional-outbox rows to the event bus."""
    from app.repositories import (
        ContentFlagRepository,
        CreatorStrikeRepository,
        ModerationDecisionRepository,
    )
    from app.services import ModerationService

    while True:
        try:
            assert DatabaseManager.session_factory is not None
            async with DatabaseManager.session_factory() as session:
                service = ModerationService(
                    flag_repo=ContentFlagRepository(session),
                    decision_repo=ModerationDecisionRepository(session),
                    strike_repo=CreatorStrikeRepository(session),
                )
                await service.drain_outbox()
        except Exception:  # noqa: BLE001 - worker must survive transient errors
            logger.exception("outbox drain iteration failed")
        await asyncio.sleep(settings.OUTBOX_POLL_INTERVAL_SECONDS)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Manage FastAPI application lifespan."""
    # Startup
    logger.info(f"Starting {settings.SERVICE_NAME} v{settings.SERVICE_VERSION}")
    logger.info(f"Environment: {settings.ENVIRONMENT}")

    # Bounded retention on DLQ topics (#553) — best-effort, never blocks.
    if settings.EVENT_PUBLISHER == "kafka":
        from wildframe_events.dlq_retention import apply_dlq_retention

        # Retention tuning is best-effort and must never block startup, so an
        # unset broker list skips the task instead of raising here.
        bootstrap_servers = settings.KAFKA_BOOTSTRAP_SERVERS
        if bootstrap_servers:
            asyncio.create_task(apply_dlq_retention(bootstrap_servers, settings.SERVICE_NAME))

    # Verify database connectivity
    db_healthy = await DatabaseManager.health_check()
    if not db_healthy:
        logger.error("Database health check failed")
        raise RuntimeError("Database is not healthy on startup")

    logger.info("All startup checks passed")

    workers_task = asyncio.create_task(_drain_outbox_worker())
    yield

    # Shutdown
    workers_task.cancel()
    try:
        await workers_task
    except asyncio.CancelledError:
        pass
    logger.info(f"Shutting down {settings.SERVICE_NAME}")
    await DatabaseManager.close()
    await close_content_client()
    logger.info("Shutdown complete")


def create_app() -> FastAPI:
    """Create and configure FastAPI application."""
    app = FastAPI(
        title=settings.SERVICE_NAME,
        version=settings.SERVICE_VERSION,
        description="Moderation Service",
        lifespan=lifespan,
        docs_url=None if settings.ENVIRONMENT == "production" else "/docs",
        redoc_url=None if settings.ENVIRONMENT == "production" else "/redoc",
        openapi_url=None if settings.ENVIRONMENT == "production" else "/openapi.json",
    )

    @app.get("/health")
    async def health() -> dict:
        """Health check endpoint."""
        db_ok = await DatabaseManager.health_check()
        return {
            "status": "healthy" if db_ok else "degraded",
            "service": "moderation",
            "version": settings.SERVICE_VERSION,
            "database": "ok" if db_ok else "unavailable",
        }

    @app.get("/ready", response_model=None)
    async def readiness() -> dict | JSONResponse:
        """Report whether the database dependency can serve requests."""
        if not await DatabaseManager.health_check():
            return JSONResponse(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                content={"status": "not ready", "reason": "database unhealthy"},
            )
        return {"status": "ready"}

    app.include_router(moderation_router)

    # Wire observability (structured JSON logs, correlation IDs, Prometheus metrics + /metrics).

    # Request body size cap (#517): reject oversized payloads before parsing.
    MAX_BODY_SIZE = 1048576  # bytes

    @app.middleware("http")
    async def limit_body_size(request: Request, call_next):
        # Middleware: answers 413 if the body is bigger than MAX_BODY_SIZE, else passes it on.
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
        return await call_next(request)

    # register_metrics=False: this service registers its own token-gated
    # /metrics below, and the SDK's public route would shadow it.
    wire_observability(
        app,
        service_name=settings.SERVICE_NAME,
        log_level=settings.LOG_LEVEL,
        register_metrics=False,
    )

    # Gate /metrics behind admin token (#469)
    from fastapi import Depends, Header, HTTPException

    # Dependency for /metrics: in production, the request must send METRICS_TOKEN as a Bearer token.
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
        from fastapi import Response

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


app = create_app()
