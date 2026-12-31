"""Business rules of the admin service: moderating users and content, system alerts, system settings
and the audit log. Routes call AdminService; it reads and writes through the repositories, commits
its own
transaction, and writes events for auth-service into the outbox in the same transaction as the
decision.
Be careful with the order of commits and events: changing it can leave auth-service enforcing an old
decision.
"""

import asyncio
import logging
import os
import socket
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from prometheus_client import Counter
from wildframe_events import DomainEvent
from wildframe_events.event import PayloadValidationError
from wildframe_events.publisher import EventTooLargeError

from app.core.secrets import is_sensitive_config_key, mask_value
from app.core.settings import settings
from app.models.admin import ContentModeration, SystemAlert, UserModeration
from app.repositories.admin import (
    AdminAuditLogRepository,
    ContentModerationRepository,
    OutboxRepository,
    SystemAlertRepository,
    SystemConfigRepository,
    UserModerationRepository,
)

# Hard ceiling for any list/bulk read, independent of route-level limits.
MAX_LIST_LIMIT = 1000
_STARTED_AT = time.monotonic()

BeforeCommit = Callable[[], Awaitable[None]]


def _clamp_limit(limit: int, maximum: int = MAX_LIST_LIMIT) -> int:
    return max(0, min(limit, maximum))


def _moderated_at_iso(value: datetime | str | None) -> str:
    # moderated_at is a DateTime column, so rows read back carry a datetime.
    # Accept an already-serialized string unchanged; fall back to "now" when
    # unset, matching the previous truthiness check.
    if not value:
        return datetime.now(UTC).isoformat()
    return value if isinstance(value, str) else value.isoformat()


logger = logging.getLogger(__name__)

OUTBOX_PUBLISH_FAILURES = Counter(
    "admin_outbox_publish_failures_total",
    "Failed outbox publish attempts (retried unless the event is unpublishable)",
    ["topic"],
)
OUTBOX_EVENTS_FAILED = Counter(
    "admin_outbox_events_failed_total",
    "Outbox events retired as failed and never delivered; needs an operator",
    ["topic"],
)


class AdminService:
    """Business rules for the admin area.

    Each method checks the current state, changes the database, writes an audit log entry
    and, for bans and suspensions, queues an event for auth-service. Commits its own work.
    """

    def __init__(self, db: AsyncSession):
        """Creates the repositories this service uses; all of them share the same database
        session.
        """
        self.db = db
        self.user_repo = UserModerationRepository(db)
        self.content_repo = ContentModerationRepository(db)
        self.alert_repo = SystemAlertRepository(db)
        self.config_repo = SystemConfigRepository(db)
        self.audit_repo = AdminAuditLogRepository(db)
        self.outbox_repo = OutboxRepository(db)

    # User Moderation
    async def moderate_user(
        self, user_id: str, status: str, reason: str | None, moderated_by: str, ip_address: str
    ) -> dict:
        from app.core.events import user_moderated_event

        existing = await self.user_repo.get_by_user_id(user_id)
        if existing is not None and existing.status == status:
            # Idempotent: the same decision already stands — do not rewrite the
            # row or duplicate the audit trail. Still (re)deliver the event:
            # the downstream enforcer (auth-service) may not have applied the
            # earlier one (e.g. it was down).
            event = user_moderated_event(
                user_id,
                status,
                moderated_by,
                _moderated_at_iso(existing.moderated_at),
            )
            await self.outbox_repo.enqueue(event.topic, event.key, event.event_id, event.payload)
            await self.db.commit()
            return self._serialize_user_moderation(existing)

        moderation = await self.user_repo.update_status(user_id, status, reason, moderated_by)
        if not moderation:
            moderation = await self.user_repo.create(user_id, status, reason, moderated_by)

        await self.audit_repo.create(
            moderated_by, f"user_moderation_{status}", "user", user_id, reason, ip_address
        )
        # Notify auth-service so suspension/ban is enforced at the login
        # boundary (admin_db and auth_db are separate by design). The event is
        # written in the same transaction as the moderation row, so a broker
        # outage cannot leave auth-service enforcing the old state (#1054).
        event = user_moderated_event(
            user_id,
            status,
            moderated_by,
            _moderated_at_iso(moderation.moderated_at),
        )
        await self.outbox_repo.enqueue(event.topic, event.key, event.event_id, event.payload)
        await self.db.commit()

        return self._serialize_user_moderation(moderation)

    async def drain_outbox(self) -> int:
        """Publish publishable outbox events; the background worker alone calls this.

        No transaction is open while publishing (#1145). The batch is claimed
        and the claim committed first; each publish then runs outside any
        transaction, and each row is settled in its own short transaction that
        only succeeds while this drain still holds the claim. A slow broker
        therefore cannot stall a transaction past
        ``idle_in_transaction_session_timeout``, and other drains skip claimed
        rows. A failed publish is retried with backoff for as long as it takes.
        Only an event the publisher rejects as invalid or oversized is retired
        as ``failed`` after ``OUTBOX_MAX_ATTEMPTS``, so it stops blocking that
        user's later events. Any other error (broker or client configuration,
        ``ValueError`` included) is never retired. At ``OUTBOX_MAX_ATTEMPTS``
        failures a critical system alert is raised either way.
        """
        from app.core.events import get_event_publisher

        # A unique name for this worker run, so every other drain can tell whose claim a row is.
        claim = f"{socket.gethostname()}:{os.getpid()}:{uuid4().hex}"
        # Claim a batch of ready events for this worker (no other drain takes them meanwhile).
        rows = await self.outbox_repo.claim_pending(
            claim,
            settings.OUTBOX_BATCH_SIZE,
            timedelta(seconds=settings.OUTBOX_CLAIM_TTL_SECONDS),
        )
        batch = [
            (
                row.id,
                row.attempts,
                DomainEvent(
                    topic=row.topic,
                    key=row.event_key or "",
                    event_id=row.event_id,
                    payload=row.payload,
                    producer=settings.SERVICE_NAME,
                ),
            )
            for row in rows
        ]
        # Save the claims now, so no database transaction stays open during the slow publish calls.
        await self.db.commit()
        # Past half the claim TTL another drain may re-claim the rows, so each
        # publish is bounded by the time left and the rest are handed back.
        deadline = time.monotonic() + settings.OUTBOX_CLAIM_TTL_SECONDS / 2
        for row_id, attempts, event in batch:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                await self.outbox_repo.release_unattempted(row_id, claim)
            else:
                try:
                    await asyncio.wait_for(get_event_publisher().publish(event), remaining)
                except Exception as exc:  # noqa: BLE001 - keep row pending for retry
                    logger.exception(
                        "outbox publish failed for event %s (topic=%s)", row_id, event.topic
                    )
                    # Nothing outside the event itself may retire a ban: aiokafka
                    # raises plain ValueError for client configuration.
                    unpublishable = isinstance(exc, (PayloadValidationError, EventTooLargeError))
                    OUTBOX_PUBLISH_FAILURES.labels(topic=event.topic).inc()
                    retired = await self.outbox_repo.release_claim(
                        row_id,
                        claim,
                        error=f"{type(exc).__name__}: {exc}",
                        max_attempts=settings.OUTBOX_MAX_ATTEMPTS if unpublishable else None,
                    )
                    # Once an event has failed enough times to need an operator, raise a critical
                    # alert.
                    if retired:
                        OUTBOX_EVENTS_FAILED.labels(topic=event.topic).inc()
                    if retired or attempts + 1 == settings.OUTBOX_MAX_ATTEMPTS:
                        outcome = "was dropped" if retired else "is still being retried"
                        message = (
                            f"outbox event {row_id} (key={event.key} "
                            f"status={event.payload.get('status')}) failed "
                            f"{attempts + 1} times and {outcome}: {type(exc).__name__}; "
                            "auth-service is not enforcing this decision"
                        )
                        logger.error(message)
                        await self.alert_repo.create(
                            "moderation_event_undelivered",
                            "critical",
                            message,
                            settings.SERVICE_NAME,
                        )
                else:
                    if not await self.outbox_repo.mark_dispatched(row_id, claim):
                        logger.warning(
                            "outbox event %s was re-claimed before it was marked dispatched; "
                            "it may be published twice",
                            row_id,
                        )
            # Each row is settled in its own short transaction.
            await self.db.commit()
        return len(batch)

    @staticmethod
    def _serialize_user_moderation(moderation) -> dict:
        """Turns a user moderation row into a plain dict for the API response."""
        return {
            "id": moderation.id,
            "user_id": moderation.user_id,
            "status": moderation.status,
            "reason": moderation.reason,
            "moderated_by": moderation.moderated_by,
            "moderated_at": moderation.moderated_at,
            "created_at": moderation.created_at,
            "updated_at": moderation.updated_at,
        }

    async def get_user_moderation_history(self, user_id: str) -> dict | None:
        moderation = await self.user_repo.get_by_user_id(user_id)
        if not moderation:
            return None
        return self._serialize_user_moderation(moderation)

    async def list_moderated_users(
        self, status: str | None = None, limit: int = 50, offset: int = 0
    ) -> list[dict]:
        """Returns a page of user moderation records, newest first.

        The limit is capped at 1000; a negative offset becomes 0.
        """
        limit = _clamp_limit(limit)
        offset = max(0, offset)
        users = await self.user_repo.list_moderated_users(status, limit, offset)
        return [self._serialize_user_moderation(u) for u in users]

    # Content Moderation
    async def flag_content(
        self,
        content_id: str,
        content_type: str,
        reason: str | None,
        flagged_by: str,
        ip_address: str,
        status: str = "flagged",
        before_commit: BeforeCommit | None = None,
    ) -> dict:
        if status == "flagged":
            existing = await self.content_repo.get_active_flag(content_id, flagged_by)
            if existing is not None:
                # Repeated reports from the same actor must not inflate flag
                # counts; return the existing open flag without a duplicate audit.
                return self._serialize_content_moderation(existing)
            moderation = await self.content_repo.create(
                content_id, content_type, status, reason, flagged_by
            )
            audit_action = "content_flagged"
        else:
            # Resolve existing open flags together, as /content/resolve does.
            # If there is no prior flag, preserve the requested state as a new
            # resolved moderation record rather than storing it as a fresh flag.
            resolved = await self.content_repo.update_status(content_id, status, flagged_by)
            if resolved is None:
                moderation = await self.content_repo.create(
                    content_id, content_type, status, reason, None
                )
                moderation.resolved_by = flagged_by
                moderation.resolved_at = datetime.now(UTC)
                await self.db.flush()
            else:
                moderation = resolved
            audit_action = f"content_resolved_{status}"

        await self.audit_repo.create(
            flagged_by, audit_action, "content", content_id, reason, ip_address
        )
        await self._commit_after(before_commit)
        return self._serialize_content_moderation(moderation)

    async def _commit_after(self, before_commit: BeforeCommit | None) -> None:
        """Commit the pending moderation and audit rows only if ``before_commit`` succeeds."""
        if before_commit is not None:
            try:
                await before_commit()
            except Exception:
                await self.db.rollback()
                raise
        await self.db.commit()

    @staticmethod
    def _serialize_content_moderation(moderation) -> dict:
        """Turns a content flag row into a plain dict for the API response."""
        return {
            "id": moderation.id,
            "content_id": moderation.content_id,
            "content_type": moderation.content_type,
            "status": moderation.status,
            "reason": moderation.reason,
            "flagged_at": moderation.flagged_at,
            "resolved_at": moderation.resolved_at,
            "created_at": moderation.created_at,
        }

    async def resolve_content_flag(
        self,
        content_id: str,
        status: str,
        resolved_by: str,
        ip_address: str,
        before_commit: BeforeCommit | None = None,
        create_if_unflagged: bool = False,
    ) -> dict | None:
        """Sets the status of the open flags of a piece of content (for example removed or
        dismissed).

        Writes an audit entry too.
        If the content was never flagged, a removal is recorded only when create_if_unflagged is
        True.
        before_commit (if given) runs before the commit; if it raises, the changes are rolled back.
        """
        moderation = await self.content_repo.update_status(content_id, status, resolved_by)
        if moderation is None:
            existing = await self.content_repo.get_by_content_id(content_id)
            removing = status == "removed"
            if existing is None and not (removing and create_if_unflagged):
                return None
            if existing is not None and (not removing or existing.status == "removed"):
                if before_commit is not None:  # re-assert the removal in the catalog
                    await before_commit()
                return self._serialize_content_moderation(existing)
            # A removal with no open flag (never flagged, or dismissed earlier) still
            # gets its own record and audit entry, committed with the catalog change.
            moderation = await self.content_repo.create(
                content_id,
                existing.content_type if existing else "movie",
                status,
                existing.reason if existing else None,
                None,
            )
            moderation.resolved_by = resolved_by
            moderation.resolved_at = datetime.now(UTC)
            await self.db.flush()
        await self.audit_repo.create(
            resolved_by, f"content_resolved_{status}", "content", content_id, None, ip_address
        )
        await self._commit_after(before_commit)
        return self._serialize_content_moderation(moderation)

    async def list_flagged_content(self, limit: int = 50, offset: int = 0) -> list[dict]:
        limit = _clamp_limit(limit)
        offset = max(0, offset)
        content = await self.content_repo.list_by_status("flagged", limit, offset)
        return [self._serialize_content_moderation(c) for c in content]

    # System Alerts
    async def create_alert(
        self,
        alert_type: str,
        severity: str,
        message: str,
        service: str,
        admin_id: str | None = None,
        ip_address: str = "0.0.0.0",
    ) -> dict:
        alert = await self.alert_repo.create(alert_type, severity, message, service)
        if admin_id:
            await self.audit_repo.create(
                admin_id=admin_id,
                action="alert_created",
                resource_type="alert",
                resource_id=str(alert.id),
                changes=f"severity={severity}",
                ip_address=ip_address,
            )
        await self.db.commit()
        return {
            "id": alert.id,
            "alert_type": alert.alert_type,
            "severity": alert.severity,
            "message": alert.message,
            "service": alert.service,
            "acknowledged": alert.acknowledged,
            "acknowledged_by": alert.acknowledged_by,
            "created_at": alert.created_at,
        }

    async def get_system_alerts(self, limit: int = 50) -> list[dict]:
        """Returns unacknowledged system alerts, newest first, up to a limit."""
        alerts = await self.alert_repo.list_unacknowledged(_clamp_limit(limit))
        return [
            {
                "id": a.id,
                "alert_type": a.alert_type,
                "severity": a.severity,
                "message": a.message,
                "service": a.service,
                "acknowledged": a.acknowledged,
                "acknowledged_by": a.acknowledged_by,
                "created_at": a.created_at,
            }
            for a in alerts
        ]

    async def acknowledge_alert(self, alert_id: int, admin_id: str, ip_address: str) -> dict | None:
        """Marks a system alert as acknowledged, writes an audit entry and commits.

        Returns None if the alert does not exist.
        """
        alert = await self.alert_repo.acknowledge(alert_id, admin_id)
        if alert:
            await self.audit_repo.create(
                admin_id=admin_id,
                action="alert_acknowledged",
                resource_type="alert",
                resource_id=str(alert.id),
                changes=None,
                ip_address=ip_address,
            )
            await self.db.commit()
            return {
                "id": alert.id,
                "alert_type": alert.alert_type,
                "acknowledged": alert.acknowledged,
                "acknowledged_by": alert.acknowledged_by,
                "acknowledged_at": alert.acknowledged_at,
            }
        return None

    async def get_critical_alerts(self) -> list[dict]:
        """Returns up to 50 active critical alerts, whether acknowledged or not."""
        alerts = await self.alert_repo.list_by_severity("critical", _clamp_limit(50))
        return [
            {
                "id": a.id,
                "alert_type": a.alert_type,
                "severity": a.severity,
                "message": a.message,
                "service": a.service,
                "acknowledged": a.acknowledged,
                "acknowledged_by": a.acknowledged_by,
                "created_at": a.created_at,
            }
            for a in alerts
        ]

    # System Configuration
    async def set_config(
        self,
        key: str,
        value: str,
        config_type: str,
        description: str | None,
        admin_id: str,
        ip_address: str,
    ) -> dict:
        sensitive = is_sensitive_config_key(key)
        config = await self.config_repo.get_by_key(key)
        if config:
            config = await self.config_repo.update(key, value, admin_id, config_type, description)
        else:
            config = await self.config_repo.create(key, value, config_type, description, admin_id)

        assert config is not None
        logged_value = mask_value(value) if sensitive else value
        await self.audit_repo.create(
            admin_id, "config_updated", "config", key, f"value={logged_value}", ip_address
        )
        await self.db.commit()
        return self._serialize_config(config, sensitive)

    @staticmethod
    def _serialize_config(config, sensitive: bool) -> dict:
        """Turns a setting into a plain dict.

        A sensitive setting (such as a key or password) is masked, so its value is not shown.
        """
        return {
            "id": config.id,
            "key": config.key,
            "value": mask_value(config.value) if sensitive else config.value,
            "config_type": config.config_type,
            "description": config.description,
            "updated_by": config.updated_by,
            "created_at": config.created_at,
            "updated_at": config.updated_at,
        }

    async def get_config(self, key: str) -> dict | None:
        config = await self.config_repo.get_by_key(key)
        if not config:
            return None
        return self._serialize_config(config, is_sensitive_config_key(config.key))

    async def list_configs(self, limit: int = 100) -> list[dict]:
        configs = await self.config_repo.list_all(_clamp_limit(limit))
        return [self._serialize_config(c, is_sensitive_config_key(c.key)) for c in configs]

    # Audit Logs
    @staticmethod
    def _serialize_audit_log(log) -> dict:
        return {
            "id": log.id,
            "admin_id": log.admin_id,
            "action": log.action,
            "resource_type": log.resource_type,
            "resource_id": log.resource_id,
            "changes": log.changes,
            "ip_address": log.ip_address,
            "created_at": log.created_at,
        }

    async def get_audit_logs(self, limit: int = 50, offset: int = 0) -> list[dict]:
        logs = await self.audit_repo.list_recent(_clamp_limit(limit), max(0, offset))
        return [self._serialize_audit_log(log) for log in logs]

    async def get_audit_logs_by_admin(self, admin_id: str, limit: int = 50) -> list[dict]:
        logs = await self.audit_repo.list_by_admin(admin_id, _clamp_limit(limit))
        return [self._serialize_audit_log(log) for log in logs]

    async def get_audit_logs_by_resource(
        self, resource_type: str, resource_id: str, limit: int = 50
    ) -> list[dict]:
        """Returns the newest audit log entries about one resource (for example one user), up to a
        limit.
        """
        logs = await self.audit_repo.list_by_resource(
            resource_type, resource_id, _clamp_limit(limit)
        )
        return [self._serialize_audit_log(log) for log in logs]

    # System Stats
    async def get_system_stats(self) -> dict:
        """Real aggregates only — no caller-supplied or placeholder numbers.

        ``total_users``/``active_users`` stay ``None``: the user directory is
        owned by user-service, which exposes no count endpoint, so this service
        cannot know them. A made-up total is worse than an explicit ``None``.
        """
        flagged_content = await self.db.scalar(
            select(func.count())
            .select_from(ContentModeration)
            .where(
                ContentModeration.is_active.is_(True),
                ContentModeration.status == "flagged",
            )
        )
        active_alerts = await self.db.scalar(
            select(func.count())
            .select_from(SystemAlert)
            .where(SystemAlert.is_active.is_(True), SystemAlert.acknowledged.is_(False))
        )
        suspended_users = await self.db.scalar(
            select(func.count())
            .select_from(UserModeration)
            .where(
                UserModeration.is_active.is_(True),
                UserModeration.status.in_(("suspended", "banned")),
            )
        )
        return {
            "total_users": None,
            "active_users": None,
            "suspended_users": suspended_users,
            "flagged_content": flagged_content,
            "active_alerts": active_alerts,
            "system_uptime_hours": (time.monotonic() - _STARTED_AT) / 3600,
        }
