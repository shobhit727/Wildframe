"""Logging configuration for User Service."""

import logging
import logging.config
from contextvars import ContextVar
from uuid import uuid4

from app.core.settings import settings

# Context variables for correlation IDs
# Empty defaults: a default of str(uuid4()) is evaluated once at import, so every
# log line outside a request shared one fake ID.
correlation_id: ContextVar[str] = ContextVar("correlation_id", default="")
request_id: ContextVar[str] = ContextVar("request_id", default="")


def set_correlation_id(cid: str | None = None) -> str:
    """Set or generate correlation ID."""
    if cid is None:
        cid = str(uuid4())
    correlation_id.set(cid)
    return cid


def set_request_id(rid: str | None = None) -> str:
    """Set or generate request ID."""
    if rid is None:
        rid = str(uuid4())
    request_id.set(rid)
    return rid


def get_correlation_id() -> str:
    """Get current correlation ID."""
    return correlation_id.get()


def get_request_id() -> str:
    """Get current request ID."""
    return request_id.get()


class ContextFilter(logging.Filter):
    """Add context variables to log records."""

    def filter(self, record):
        record.correlation_id = get_correlation_id()
        record.request_id = get_request_id()
        return True


def setup_logging(log_level: str = "INFO"):
    """Setup structured JSON logging."""
    logging_config = {
        "version": 1,
        "disable_existing_loggers": False,
        "formatters": {
            # The shared SDK formatter, so this service emits the same schema
            # (timestamp, level, logger, request_id, correlation_id, trace_id,
            # span_id, service_name, service) as every other one (#1300).
            "json": {
                "()": "wildframe_observability.logging.JSONFormatter",
                "service_name": settings.SERVICE_NAME,
            },
            "standard": {
                "format": "%(asctime)s [%(levelname)s] %(name)s: %(message)s [correlation_id=%(correlation_id)s]",
            },
        },
        "filters": {
            "context": {
                "()": ContextFilter,
            },
        },
        "handlers": {
            "console": {
                "class": "logging.StreamHandler",
                "level": log_level,
                "formatter": "json",
            },
        },
        "root": {
            "level": log_level,
            "handlers": ["console"],
        },
        "loggers": {
            "app": {
                "level": log_level,
                "handlers": ["console"],
                "propagate": False,
            },
            "sqlalchemy": {
                "level": "WARNING",
                "handlers": ["console"],
                "propagate": False,
            },
            "aiokafka": {
                "level": "WARNING",
                "handlers": ["console"],
                "propagate": False,
            },
        },
    }

    logging.config.dictConfig(logging_config)
