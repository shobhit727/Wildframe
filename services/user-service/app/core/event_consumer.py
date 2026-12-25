"""Kafka consumer for user.registered events.

auth-service owns registration; user-service owns profiles. This consumer
provisions the default profile (+ preferences + free subscription) the moment
an account is created, so the account page never 404s for a fresh user.

At-least-once delivery: create_user_profile is effectively idempotent for a
given user (unique profile row). The offset is committed only after the event
has been applied, so a failed provisioning stops the consumer and is
redelivered on restart instead of being committed and lost. A payload with no
usable user_id can never be applied, so it is committed as skipped rather than
blocking the partition forever.
"""

import logging
import os
import ssl
from typing import Any
from uuid import UUID

logger = logging.getLogger(__name__)

CONSUMER_GROUP = "user-service"
USER_REGISTERED_TOPIC = "user.registered"


async def _provision_profile(
    session_factory, user_id: str, adult_declared: bool = False, country: str | None = None
) -> None:
    """Create the default rows for a freshly registered user."""
    from app.repositories import (
        UserDeviceRepository,
        UserPreferenceRepository,
        UserProfileRepository,
        UserSubscriptionProfileRepository,
    )
    from app.services import UserService
    from app.services.viewing import ensure_adult_profile, record_declared_adult

    async with session_factory() as session:
        service = UserService(
            UserProfileRepository(session),
            UserDeviceRepository(session),
            UserPreferenceRepository(session),
            UserSubscriptionProfileRepository(session),
        )
        await service.create_user_profile(UUID(user_id))
        await ensure_adult_profile(session, UUID(user_id))
        if adult_declared:
            await record_declared_adult(session, UUID(user_id), country)


def _kafka_consumer_options() -> dict:
    security_protocol = os.getenv("KAFKA_SECURITY_PROTOCOL", "PLAINTEXT")
    options: dict[str, Any] = {
        "security_protocol": security_protocol,
        "client_id": os.getenv("KAFKA_CLIENT_ID", "user-service"),
    }
    sasl_mechanism = os.getenv("KAFKA_SASL_MECHANISM")
    sasl_username = os.getenv("KAFKA_SASL_USERNAME")
    sasl_password = os.getenv("KAFKA_SASL_PASSWORD")
    if sasl_mechanism:
        options["sasl_mechanism"] = sasl_mechanism
    if sasl_username:
        options["sasl_plain_username"] = sasl_username
    if sasl_password:
        options["sasl_plain_password"] = sasl_password

    ca_location = os.getenv("KAFKA_SSL_CA_LOCATION")
    if ca_location:
        options["ssl_context"] = ssl.create_default_context(cafile=ca_location)
    elif security_protocol in ("SSL", "SASL_SSL") and os.getenv(
        "KAFKA_SSL_INSECURE", "false"
    ).lower() not in ("false", "0", "no"):
        ssl_context = ssl.create_default_context()
        ssl_context.check_hostname = False
        ssl_context.verify_mode = ssl.CERT_NONE
        options["ssl_context"] = ssl_context
    return options


async def run_user_registered_consumer(session_factory) -> None:
    """Long-running consumer task. Exits quietly when Kafka is unreachable."""
    bootstrap = os.getenv("KAFKA_BOOTSTRAP_SERVERS", "kafka:29092")
    try:
        from aiokafka import AIOKafkaConsumer
    except ImportError:  # pragma: no cover
        logger.warning("aiokafka not installed; user.registered consumer disabled")
        return

    consumer = AIOKafkaConsumer(
        USER_REGISTERED_TOPIC,
        bootstrap_servers=bootstrap,
        group_id=CONSUMER_GROUP,
        enable_auto_commit=False,
        auto_offset_reset="earliest",
        **_kafka_consumer_options(),
    )
    try:
        await consumer.start()
        logger.info("user.registered consumer started (%s)", bootstrap)
        async for msg in consumer:
            import json

            try:
                event = json.loads(msg.value.decode("utf-8"))
                payload = event.get("payload", event) if isinstance(event, dict) else {}
                user_id = str(UUID(str(payload["user_id"])))
            except (ValueError, TypeError, KeyError):
                # A payload with no usable user_id can never be applied, so it
                # is committed as skipped instead of blocking the partition.
                logger.exception("skipping malformed user.registered at offset %s", msg.offset)
                await consumer.commit()
                continue

            country = payload.get("country")
            await _provision_profile(
                session_factory,
                user_id,
                adult_declared=payload.get("adult_declared") is True,
                country=country if isinstance(country, str) and len(country) == 2 else None,
            )
            # Commit only after the event landed. Committing from a finally
            # block (or before the next event) would advance the committed
            # offset past an unapplied registration and lose it for good.
            await consumer.commit()
    except Exception:  # noqa: BLE001
        logger.exception("user.registered consumer stopped")
    finally:
        try:
            await consumer.stop()
        except Exception:  # noqa: BLE001
            pass
