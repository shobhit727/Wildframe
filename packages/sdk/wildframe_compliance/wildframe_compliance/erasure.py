"""Account deletion and data export, the part every service shares.

A service describes its personal data once, as a :class:`PrivacyMap`, and calls
:func:`attach_privacy`. That gives it:

* a consumer for ``user.deletion_requested`` which applies the map in one
  transaction, commits, and only then answers on ``user.data_erased``;
* ``GET /api/v1/privacy-export/mine``, the caller's own rows as JSON;
* a periodic purge of rows older than their retention setting.

Deletion is idempotent, so a redelivered event is harmless. A failed one is not
redelivered by Kafka: the coordinator in auth-service publishes again until every
service has answered (docs/runbooks/account-deletion.md).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import ssl
import uuid
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from enum import Enum
from typing import Any

from fastapi import Depends, HTTPException, Request
from sqlalchemy import delete, func, select, update

logger = logging.getLogger(__name__)

# Mirrors wildframe_events.Topic (not every image ships that package);
# tests/test_privacy_topics.py keeps the two equal.
DELETION_TOPIC = "user.deletion_requested"
ERASED_TOPIC = "user.data_erased"

EXPORT_PATH = "/api/v1/internal/privacy-export"
ZERO_UUID = uuid.UUID(int=0)

# Never leave the service, not even in the owner's own export.
SECRET_COLUMNS = frozenset(
    {
        "password_hash",
        "mfa_secret",
        "token_hash",
        "verification_token",
        "idempotency_key",
        # internal notes and storage paths, not the person's own data
        "result_location",
        "rejection_reason",
        "verified_by",
    }
)


@dataclass(frozen=True)
class Delete:
    model: Any
    column: str = "user_id"


@dataclass(frozen=True)
class Anonymise:
    """Keep the row, overwrite ``values``. ``reason`` says why the row stays."""

    model: Any
    values: dict[str, Any]
    reason: str
    column: str = "user_id"


@dataclass(frozen=True)
class Keep:
    model: Any
    reason: str
    column: str = "user_id"


@dataclass(frozen=True)
class Expire:
    """Delete rows whose ``time_column`` is older than the ``env`` setting (days)."""

    model: Any
    time_column: str
    env: str
    default_days: int


Rule = Delete | Anonymise | Keep


@dataclass(frozen=True)
class PrivacyMap:
    service: str
    rules: tuple[Rule, ...]
    expiries: tuple[Expire, ...] = ()


def _value(model: Any, column: str, user_id: uuid.UUID) -> Any:
    """The id in the column's own type (a few tables store it as text)."""
    try:
        python_type = getattr(model, column).type.python_type
    except NotImplementedError:
        python_type = uuid.UUID
    return str(user_id) if python_type is str else user_id


def _matches(rule: Rule, user_id: uuid.UUID) -> Any:
    return getattr(rule.model, rule.column) == _value(rule.model, rule.column, user_id)


async def _count(session: Any, rule: Rule, user_id: uuid.UUID) -> int:
    query = select(func.count()).select_from(rule.model).where(_matches(rule, user_id))
    return int((await session.execute(query)).scalar_one())


async def erase(session: Any, privacy: PrivacyMap, user_id: uuid.UUID) -> dict[str, Any]:
    """Apply the map for one user. The caller commits.

    ``remaining`` counts rows that should be gone and are not, which is the proof
    the coordinator checks.
    """
    summary: dict[str, Any] = {"deleted": {}, "anonymised": {}, "kept": {}, "remaining": 0}
    for rule in privacy.rules:
        table = rule.model.__tablename__
        if isinstance(rule, Delete):
            result = await session.execute(delete(rule.model).where(_matches(rule, user_id)))
            summary["deleted"][table] = summary["deleted"].get(table, 0) + result.rowcount
            summary["remaining"] += await _count(session, rule, user_id)
        elif isinstance(rule, Anonymise):
            result = await session.execute(
                update(rule.model).where(_matches(rule, user_id)).values(**rule.values)
            )
            summary["anonymised"][table] = {"rows": result.rowcount, "reason": rule.reason}
        else:
            rows = await _count(session, rule, user_id)
            summary["kept"][table] = {"rows": rows, "reason": rule.reason}
    return summary


def _json_value(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float, str, list, dict)):
        return value
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, (uuid.UUID, Decimal)):
        return str(value)
    return str(value)


async def export(session: Any, privacy: PrivacyMap, user_id: uuid.UUID) -> dict[str, list]:
    """Every row the map knows about for this user, without secrets."""
    data: dict[str, list] = {}
    for rule in privacy.rules:
        mapper = rule.model.__mapper__
        rows = (
            (await session.execute(select(rule.model).where(_matches(rule, user_id))))
            .scalars()
            .all()
        )
        items = data.setdefault(rule.model.__tablename__, [])
        for row in rows:
            item = {
                attr.columns[0].name: _json_value(getattr(row, attr.key))
                for attr in mapper.column_attrs
                if attr.columns[0].name not in SECRET_COLUMNS
            }
            if item not in items:
                items.append(item)
    return data


async def purge(session: Any, privacy: PrivacyMap, now: datetime | None = None) -> dict[str, int]:
    """Apply the retention periods. A period of 0 or less keeps the rows."""
    now = now or datetime.now(UTC)
    removed: dict[str, int] = {}
    for expiry in privacy.expiries:
        days = int(os.getenv(expiry.env, str(expiry.default_days)))
        if days <= 0:
            continue
        column = getattr(expiry.model, expiry.time_column)
        cutoff = now - timedelta(days=days)
        if not getattr(column.type, "timezone", False):
            cutoff = cutoff.replace(tzinfo=None)
        result = await session.execute(delete(expiry.model).where(column < cutoff))
        removed[expiry.model.__tablename__] = result.rowcount
    return removed


def kafka_options(service: str) -> dict[str, Any]:
    protocol = os.getenv("KAFKA_SECURITY_PROTOCOL", "PLAINTEXT")
    options: dict[str, Any] = {
        "bootstrap_servers": os.getenv("KAFKA_BOOTSTRAP_SERVERS", "kafka:29092"),
        "security_protocol": protocol,
        "client_id": os.getenv("KAFKA_CLIENT_ID", service),
    }
    for env, key in (
        ("KAFKA_SASL_MECHANISM", "sasl_mechanism"),
        ("KAFKA_SASL_USERNAME", "sasl_plain_username"),
        ("KAFKA_SASL_PASSWORD", "sasl_plain_password"),
    ):
        if os.getenv(env):
            options[key] = os.environ[env]
    ca = os.getenv("KAFKA_SSL_CA_LOCATION")
    if ca:
        options["ssl_context"] = ssl.create_default_context(cafile=ca)
    elif protocol in ("SSL", "SASL_SSL") and os.getenv(
        "KAFKA_SSL_INSECURE", "false"
    ).lower() not in (
        "false",
        "0",
        "no",
    ):
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        options["ssl_context"] = context
    return options


async def publish_json(service: str, topic: str, key: str, payload: dict) -> None:
    """Send one event and wait for the broker to acknowledge it."""
    from aiokafka import AIOKafkaProducer

    producer = AIOKafkaProducer(**kafka_options(service), acks="all")
    await producer.start()
    try:
        body = {"topic": topic, "key": key, "producer": service, "payload": payload}
        await producer.send_and_wait(topic, json.dumps(body).encode(), key=key.encode())
    finally:
        await producer.stop()


def event_payload(raw: bytes) -> dict | None:
    """The payload of an event carrying ``request_id`` and ``user_id``, else None."""
    try:
        event = json.loads(raw.decode("utf-8"))
        payload = event.get("payload", event)
        uuid.UUID(str(payload["user_id"]))
        uuid.UUID(str(payload["request_id"]))
    except (ValueError, TypeError, KeyError, AttributeError):
        return None
    return payload


async def handle_deletion(
    raw: bytes,
    privacy: PrivacyMap,
    session_scope: Callable[[], Any],
    publish: Callable[..., Awaitable[None]] = publish_json,
) -> None:
    """Erase, commit, then answer. Raises if any step fails, so no answer is sent."""
    payload = event_payload(raw)
    if payload is None:
        logger.error("skipping malformed %s event", DELETION_TOPIC)
        return
    async with session_scope() as session:
        summary = await erase(session, privacy, uuid.UUID(payload["user_id"]))
        await session.commit()
    await publish(
        privacy.service,
        ERASED_TOPIC,
        f"erased:{payload['request_id']}:{privacy.service}",
        {
            "request_id": payload["request_id"],
            "user_id": payload["user_id"],
            "service": privacy.service,
            "summary": summary,
        },
    )


async def consume(
    topic: str, service: str, handler: Callable[[bytes], Awaitable[None]], retry_seconds: int = 30
) -> None:
    """Run ``handler`` over ``topic`` until cancelled, reconnecting on failure.

    A message whose handler raises is logged and passed over: the coordinator
    sends it again, so one bad service state never blocks the partition.
    """
    from aiokafka import AIOKafkaConsumer

    while True:
        consumer = None
        try:
            consumer = AIOKafkaConsumer(
                topic,
                group_id=os.getenv("KAFKA_GROUP_ID", service),
                enable_auto_commit=False,
                auto_offset_reset="earliest",
                **kafka_options(service),
            )
            await consumer.start()
            async for message in consumer:
                try:
                    await handler(message.value)
                except Exception as exc:  # noqa: BLE001 - the coordinator retries
                    # The type only: a database error quotes the statement's values.
                    logger.error(
                        "%s failed at offset %s: %s", topic, message.offset, type(exc).__name__
                    )
                await consumer.commit()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.warning("%s consumer stopped; reconnecting", topic)
        finally:
            if consumer is not None:
                try:
                    await consumer.stop()
                except Exception:  # noqa: BLE001
                    logger.debug("consumer stop failed", exc_info=True)
        await asyncio.sleep(retry_seconds)


async def every(seconds: int, task: Callable[[], Awaitable[Any]]) -> None:
    """Run ``task`` forever with ``seconds`` between runs; failures are logged.

    The first run waits a little, so a process that stops straight after
    starting is never cancelled in the middle of a database call.
    """
    await asyncio.sleep(min(seconds, 30))
    while True:
        try:
            await task()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.error("periodic task failed: %s", type(exc).__name__)
        await asyncio.sleep(seconds)


def run_in_lifespan(app: Any, *factories: Callable[[], Awaitable[Any]]) -> None:
    """Start background tasks with the app and cancel them when it stops."""
    inner = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(application: Any):
        async with inner(application) as state:
            tasks = [asyncio.create_task(factory()) for factory in factories]
            try:
                yield state
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)

    app.router.lifespan_context = lifespan


# Sign-in between services: a short-lived token auth-service signs with the key
# whose public half every service already verifies. A user's token is refused
# (other type and audience), and this one is refused wherever a user's is asked.
INTERNAL_AUDIENCE = "wildframe-internal"
INTERNAL_TYPE = "internal"
INTERNAL_CALLER = "auth-service"
INTERNAL_SUBSCRIPTION_PATH = "/api/v1/internal/subscription"


def require_internal_caller(jwks_url: str, issuer: str) -> Callable[..., Any]:
    """Dependency for a route only auth-service may call, about one user."""

    async def check(user_id: uuid.UUID, request: Request) -> uuid.UUID:
        from wildframe_auth.verifier import (
            JWKSUnavailableError,
            JWTError,
            verify_token_with_jwks,
        )

        scheme, _, token = request.headers.get("authorization", "").partition(" ")
        if scheme != "Bearer" or not token:
            raise HTTPException(401, "Service sign-in required")
        try:
            claims = await verify_token_with_jwks(
                token,
                audience=INTERNAL_AUDIENCE,
                issuer=issuer,
                url=jwks_url,
                expected_type=INTERNAL_TYPE,
            )
        except JWKSUnavailableError as exc:
            raise HTTPException(503, "Token verification is unavailable") from exc
        except JWTError as exc:
            raise HTTPException(401, "Service sign-in required") from exc
        # The token names one user, so a captured one opens nothing else.
        if claims.get("sub") != INTERNAL_CALLER or claims.get("user_id") != str(user_id):
            raise HTTPException(403, "Not allowed")
        return user_id

    return check


def account_data_enabled() -> bool:
    return os.getenv("ACCOUNT_DATA_ROUTES_ENABLED", "false").lower() in ("true", "1", "yes")


def _require_account_data_enabled() -> None:
    if not account_data_enabled():
        raise HTTPException(404, "Not Found")


def attach_privacy(
    app: Any,
    privacy: PrivacyMap,
    session_scope: Callable[[], Any],
    jwks_url: str,
    issuer: str,
) -> None:
    """Give a service its deletion consumer, export route and retention purge.

    The export route is internal: the gateway refuses it, only auth-service can
    call it (after asking the user for the password again), and while account
    data routes are off it answers 404.
    """
    check_caller = require_internal_caller(jwks_url, issuer)

    async def export_for(user_id: uuid.UUID = Depends(check_caller)) -> dict:
        async with session_scope() as session:
            return {
                "service": privacy.service,
                "data": await export(session, privacy, user_id),
            }

    app.add_api_route(
        EXPORT_PATH + "/{user_id}",
        export_for,
        methods=["GET"],
        tags=["internal"],
        dependencies=[Depends(_require_account_data_enabled)],
    )

    async def handler(raw: bytes) -> None:
        await handle_deletion(raw, privacy, session_scope)

    factories = [lambda: consume(DELETION_TOPIC, privacy.service, handler)]
    if privacy.expiries:

        async def purge_once() -> None:
            async with session_scope() as session:
                removed = await purge(session, privacy)
                await session.commit()
            logger.info("retention purge: %s", removed)

        factories.append(
            lambda: every(int(os.getenv("RETENTION_PURGE_INTERVAL_SECONDS", "3600")), purge_once)
        )
    run_in_lifespan(app, *factories)
