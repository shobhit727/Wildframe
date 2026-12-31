"""Database queries for the admin service, one class per table: user moderation, content flags,
system alerts, system settings, the admin audit log and the outbox (events waiting to be sent).
Methods only flush to the session; the caller commits. The audit log is append-only: no update or
delete.
Do not add secrets to logged changes; create() removes them first.
"""

from datetime import UTC, datetime, timedelta

from sqlalchemy import and_, case, desc, or_, select, update
from sqlalchemy.orm import aliased
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.secrets import redact_secrets
from app.models.admin import (
    AdminAuditLog,
    AuditLogAppendOnlyError,
    ContentModeration,
    OutboxEvent,
    SystemAlert,
    SystemConfig,
    UserModeration,
)


# Database queries for the per-user moderation decisions (the user_moderation table).
class UserModerationRepository:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def create(
        self, user_id: str, status: str, reason: str | None, moderated_by: str
    ) -> UserModeration:
        """Adds a new moderation record and flushes it; the caller commits."""
        moderation = UserModeration(
            user_id=user_id, status=status, reason=reason, moderated_by=moderated_by
        )
        self.db.add(moderation)
        await self.db.flush()
        await self.db.refresh(moderation)
        return moderation

    async def get_by_user_id(self, user_id: str, for_update: bool = False) -> UserModeration | None:
        """Returns the newest moderation record of a user, or None.
        for_update locks that row until the transaction ends (used before changing it).
        """
        query = (
            select(UserModeration)
            .where(UserModeration.user_id == user_id)
            .order_by(desc(UserModeration.created_at), UserModeration.id.desc())
        )
        if for_update:
            # The caller has usually loaded this row already; without
            # populate_existing the locked read hands back that stale object.
            query = query.with_for_update().execution_options(populate_existing=True)
        result = await self.db.execute(query)
        return result.scalars().first()

    async def list_moderated_users(
        self, status: str | None = None, limit: int = 50, offset: int = 0
    ) -> list[UserModeration]:
        """Lists active moderation records, newest first, optionally one status only, with
        paging.
        """
        query = select(UserModeration).where(UserModeration.is_active.is_(True))
        if status:
            query = query.where(UserModeration.status == status)
        query = (
            query.order_by(desc(UserModeration.created_at), desc(UserModeration.id))
            .limit(limit)
            .offset(offset)
        )
        result = await self.db.execute(query)
        return list(result.scalars().all())

    async def update_status(
        self, user_id: str, status: str, reason: str | None, moderated_by: str
    ) -> UserModeration | None:
        """Sets a new status on the user's newest record and stamps the time of this decision.
        The time always moves forward, so the auth service can drop out-of-order events.
        Returns None when the user has no record.
        """
        moderation = await self.get_by_user_id(user_id, for_update=True)
        if moderation:
            moderation.status = status
            moderation.reason = reason
            moderation.moderated_by = moderated_by
            # Strictly increasing per user: auth-service drops an event older
            # than the last one it applied, and another pod's wall clock may
            # be behind the one that stamped the previous decision.
            now = datetime.now(UTC)
            previous = moderation.moderated_at
            if previous is not None:
                if previous.tzinfo is None:  # SQLite drops tzinfo
                    previous = previous.replace(tzinfo=UTC)
                now = max(now, previous + timedelta(microseconds=1))
            moderation.moderated_at = now
            await self.db.flush()
            await self.db.refresh(moderation)
        return moderation


# Database queries for flags on content, raised by users or by the system.
class ContentModerationRepository:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def create(
        self,
        content_id: str,
        content_type: str,
        status: str,
        reason: str | None,
        flagged_by: str | None = None,
    ) -> ContentModeration:
        """Adds a new content flag and flushes it; the caller commits."""
        moderation = ContentModeration(
            content_id=content_id,
            content_type=content_type,
            status=status,
            reason=reason,
            flagged_by=flagged_by,
        )
        self.db.add(moderation)
        await self.db.flush()
        await self.db.refresh(moderation)
        return moderation

    async def get_by_id(self, moderation_id: int) -> ContentModeration | None:
        """Returns one content flag by its id, or None."""
        return await self.db.get(ContentModeration, moderation_id)

    async def get_by_content_id(
        self, content_id: str, for_update: bool = False
    ) -> ContentModeration | None:
        """Returns the newest flag of a piece of content, or None; for_update locks it."""
        query = (
            select(ContentModeration)
            .where(ContentModeration.content_id == content_id)
            .order_by(desc(ContentModeration.created_at), ContentModeration.id.desc())
        )
        if for_update:
            query = query.with_for_update()
        result = await self.db.execute(query)
        return result.scalars().first()

    async def get_active_flag(self, content_id: str, flagged_by: str) -> ContentModeration | None:
        """Latest still-open flag of ``content_id`` raised by ``flagged_by``."""
        result = await self.db.execute(
            select(ContentModeration)
            .where(
                and_(
                    ContentModeration.content_id == content_id,
                    ContentModeration.flagged_by == flagged_by,
                    ContentModeration.is_active.is_(True),
                    ContentModeration.status == "flagged",
                )
            )
            .order_by(desc(ContentModeration.created_at), ContentModeration.id.desc())
        )
        return result.scalars().first()

    async def list_by_status(
        self, status: str, limit: int = 50, offset: int = 0
    ) -> list[ContentModeration]:
        """Lists active content flags with a given status, newest flagged first, with paging."""
        query = (
            select(ContentModeration)
            .where(and_(ContentModeration.is_active.is_(True), ContentModeration.status == status))
            .order_by(desc(ContentModeration.flagged_at), desc(ContentModeration.id))
            .limit(limit)
            .offset(offset)
        )
        result = await self.db.execute(query)
        return list(result.scalars().all())

    async def update_status(
        self, content_id: str, status: str, resolved_by: str
    ) -> ContentModeration | None:
        """Resolves every open ('flagged') flag of a piece of content with the new status.
        Locks the rows and records who resolved it and when. Returns the first one, or None if
        nothing was open.
        """
        result = await self.db.execute(
            select(ContentModeration)
            .where(
                ContentModeration.content_id == content_id,
                ContentModeration.is_active.is_(True),
                ContentModeration.status == "flagged",
            )
            .order_by(desc(ContentModeration.created_at), ContentModeration.id.desc())
            .with_for_update()
        )
        flags = list(result.scalars().all())
        resolved_at = datetime.now(UTC)
        for moderation in flags:
            moderation.status = status
            moderation.resolved_by = resolved_by
            moderation.resolved_at = resolved_at
        await self.db.flush()
        return flags[0] if flags else None


# Database queries for system alerts (problems seen by a service, shown to admins).
class SystemAlertRepository:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def create(
        self, alert_type: str, severity: str, message: str, service: str
    ) -> SystemAlert:
        """Adds a new system alert and flushes it; the caller commits."""
        alert = SystemAlert(
            alert_type=alert_type, severity=severity, message=message, service=service
        )
        self.db.add(alert)
        await self.db.flush()
        await self.db.refresh(alert)
        return alert

    async def get_by_id(self, alert_id: int) -> SystemAlert | None:
        """Returns one alert by its id, or None."""
        return await self.db.get(SystemAlert, alert_id)

    async def list_unacknowledged(self, limit: int = 50) -> list[SystemAlert]:
        """Lists active alerts nobody has acknowledged yet, newest first."""
        query = (
            select(SystemAlert)
            .where(and_(SystemAlert.is_active.is_(True), SystemAlert.acknowledged.is_(False)))
            .order_by(desc(SystemAlert.created_at), desc(SystemAlert.id))
            .limit(limit)
        )
        result = await self.db.execute(query)
        return list(result.scalars().all())

    async def list_by_severity(self, severity: str, limit: int = 50) -> list[SystemAlert]:
        """Lists active alerts of one severity, newest first."""
        query = (
            select(SystemAlert)
            .where(and_(SystemAlert.is_active.is_(True), SystemAlert.severity == severity))
            .order_by(desc(SystemAlert.created_at), desc(SystemAlert.id))
            .limit(limit)
        )
        result = await self.db.execute(query)
        return list(result.scalars().all())

    async def acknowledge(self, alert_id: int, admin_id: str) -> SystemAlert | None:
        """Marks an alert as acknowledged by an admin. Only the first acknowledgement counts.
        Returns the alert, or None if it does not exist.
        """
        alert = await self.get_by_id(alert_id)
        if alert and not alert.acknowledged:
            alert.acknowledged = True
            alert.acknowledged_by = admin_id
            alert.acknowledged_at = datetime.now(UTC)
            await self.db.flush()
            await self.db.refresh(alert)
        return alert


# Database queries for system settings (a key and a value, changed by admins).
class SystemConfigRepository:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def create(
        self, key: str, value: str, config_type: str, description: str | None, updated_by: str
    ) -> SystemConfig:
        """Adds a new setting and flushes it; the caller commits."""
        config = SystemConfig(
            key=key,
            value=value,
            config_type=config_type,
            description=description,
            updated_by=updated_by,
        )
        self.db.add(config)
        await self.db.flush()
        await self.db.refresh(config)
        return config

    async def get_by_key(self, key: str) -> SystemConfig | None:
        """Returns the setting with this key, or None."""
        result = await self.db.execute(select(SystemConfig).where(SystemConfig.key == key))
        return result.scalars().first()

    async def list_all(self, limit: int = 100) -> list[SystemConfig]:
        """Lists active settings sorted by key, up to a limit."""
        query = (
            select(SystemConfig)
            .where(SystemConfig.is_active.is_(True))
            .order_by(SystemConfig.key)
            .limit(limit)
        )
        result = await self.db.execute(query)
        return list(result.scalars().all())

    async def update(
        self, key: str, value: str, updated_by: str, config_type: str, description: str | None
    ) -> SystemConfig | None:
        """Changes an existing setting; returns None when the key does not exist (it does not
        create one).
        """
        config = await self.get_by_key(key)
        if config:
            config.value = value
            config.updated_by = updated_by
            config.config_type = config_type
            config.description = description
            await self.db.flush()
            await self.db.refresh(config)
        return config


class AdminAuditLogRepository:
    """Append-only audit persistence.

    Records can only be created and read. Any update or delete attempt is
    rejected (see also the ORM-level guards on ``AdminAuditLog``); corrections
    must be recorded as new events.
    """

    def __init__(self, db: AsyncSession):
        self.db = db

    async def create(
        self,
        admin_id: str,
        action: str,
        resource_type: str,
        resource_id: str,
        changes: str | None,
        ip_address: str,
    ) -> AdminAuditLog:
        """Writes one audit log entry (who did what to which resource, from which IP) and flushes
        it.
        Secrets in the changes text are removed before saving. The entry cannot be changed later.
        """
        log = AdminAuditLog(
            admin_id=admin_id,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            changes=redact_secrets(changes),
            ip_address=ip_address,
        )
        self.db.add(log)
        await self.db.flush()
        await self.db.refresh(log)
        return log

    async def update(self, *args, **kwargs) -> AdminAuditLog:
        raise AuditLogAppendOnlyError(
            "admin audit logs are append-only: corrections must be recorded as new events"
        )

    async def delete(self, *args, **kwargs) -> None:
        raise AuditLogAppendOnlyError("admin audit logs are append-only: deletion is not permitted")

    async def list_recent(self, limit: int = 50, offset: int = 0) -> list[AdminAuditLog]:
        """Returns the newest audit log entries, with paging. Read-only."""
        query = (
            select(AdminAuditLog)
            .order_by(desc(AdminAuditLog.created_at), desc(AdminAuditLog.id))
            .limit(limit)
            .offset(offset)
        )
        result = await self.db.execute(query)
        return list(result.scalars().all())

    async def list_by_admin(self, admin_id: str, limit: int = 50) -> list[AdminAuditLog]:
        """Returns the newest audit log entries of one admin. Read-only."""
        query = (
            select(AdminAuditLog)
            .where(AdminAuditLog.admin_id == admin_id)
            .order_by(desc(AdminAuditLog.created_at), desc(AdminAuditLog.id))
            .limit(limit)
        )
        result = await self.db.execute(query)
        return list(result.scalars().all())

    async def list_by_resource(
        self, resource_type: str, resource_id: str, limit: int = 50
    ) -> list[AdminAuditLog]:
        """Returns the newest audit log entries about one resource. Read-only."""
        query = (
            select(AdminAuditLog)
            .where(
                and_(
                    AdminAuditLog.resource_type == resource_type,
                    AdminAuditLog.resource_id == resource_id,
                )
            )
            .order_by(desc(AdminAuditLog.created_at), desc(AdminAuditLog.id))
            .limit(limit)
        )
        result = await self.db.execute(query)
        return list(result.scalars().all())


# Longest wait between two publish attempts of one outbox row.
MAX_BACKOFF_SECONDS = 300


class OutboxRepository:
    """Events that must survive the gap between a DB commit and the broker."""

    def __init__(self, db: AsyncSession):
        self.db = db

    async def enqueue(
        self, topic: str, event_key: str | None, event_id: str, payload: dict
    ) -> OutboxEvent:
        """Adds an event to the outbox in the same transaction as the change it describes.
        A background worker sends it to the message broker later, so a broker outage cannot lose it.
        """
        event = OutboxEvent(
            topic=topic,
            event_key=event_key,
            event_id=event_id,
            payload=payload,
            status="pending",
        )
        self.db.add(event)
        await self.db.flush()
        return event

    async def claim_pending(
        self, claimed_by: str, limit: int, claim_ttl: timedelta
    ) -> list[OutboxEvent]:
        """Claim up to ``limit`` publishable rows for ``claimed_by`` (#1145 pattern).

        One ``UPDATE ... WHERE id IN (SELECT ... FOR UPDATE SKIP LOCKED)
        RETURNING`` stamps ``claimed_by``/``claimed_at`` on rows that are
        unclaimed or whose claim is older than ``claim_ttl``. The caller must
        commit right away: the claim, not a held row lock, keeps other drains
        off the rows while they publish with no transaction open.

        A Kafka key determines a partition, so only the oldest pending event
        for each (topic, key) is released; a newer event never overtakes an
        older one that is claimed elsewhere or awaiting retry. ``failed`` rows
        are not pending, so they do not block their key.
        """
        earlier = aliased(OutboxEvent)
        same_partition = and_(
            earlier.topic == OutboxEvent.topic,
            or_(
                earlier.event_key == OutboxEvent.event_key,
                and_(earlier.event_key.is_(None), OutboxEvent.event_key.is_(None)),
            ),
        )
        precedes = or_(
            earlier.created_at < OutboxEvent.created_at,
            and_(
                earlier.created_at == OutboxEvent.created_at,
                earlier.id < OutboxEvent.id,
            ),
        )
        has_earlier_pending = (
            select(earlier.id).where(earlier.status == "pending", same_partition, precedes).exists()
        )
        now = datetime.now(UTC)
        claimable = (
            select(OutboxEvent.id)
            .where(
                OutboxEvent.status == "pending",
                or_(OutboxEvent.claimed_at.is_(None), OutboxEvent.claimed_at < now - claim_ttl),
                or_(OutboxEvent.next_attempt_at.is_(None), OutboxEvent.next_attempt_at <= now),
                ~has_earlier_pending,
            )
            .order_by(OutboxEvent.created_at, OutboxEvent.id)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        result = await self.db.execute(
            update(OutboxEvent)
            .where(OutboxEvent.id.in_(claimable))
            .values(claimed_by=claimed_by, claimed_at=now)
            .returning(OutboxEvent),
            execution_options={"synchronize_session": False, "populate_existing": True},
        )
        # RETURNING carries no order; restore the FIFO the subquery picked by.
        return sorted(result.scalars().all(), key=lambda row: (row.created_at, row.id))

    async def mark_dispatched(self, event_id: int, claimed_by: str) -> bool:
        """Retire a row this drain still holds the claim on."""
        result = await self.db.execute(
            update(OutboxEvent)
            .where(
                OutboxEvent.id == event_id,
                OutboxEvent.claimed_by == claimed_by,
                OutboxEvent.status == "pending",
            )
            .values(status="dispatched", dispatched_at=datetime.now(UTC))
            .returning(OutboxEvent.id)
        )
        return result.scalar_one_or_none() is not None

    async def release_claim(
        self, event_id: int, claimed_by: str, *, error: str | None, max_attempts: int | None
    ) -> bool:
        """Hand a row this drain failed to publish back, counting the failure.

        The row is claimable again after an exponential backoff (2s, 4s, ...
        capped at ``MAX_BACKOFF_SECONDS``). ``max_attempts`` is None for a
        transient failure, which is retried forever; a number is passed only
        for an unpublishable event, which becomes ``failed`` at that many
        attempts. Returns True when it just became failed.
        """
        attempts = await self.db.scalar(
            select(OutboxEvent.attempts).where(OutboxEvent.id == event_id)
        )
        delay = min(2 ** min((attempts or 0) + 1, 16), MAX_BACKOFF_SECONDS)
        values: dict = {
            "attempts": OutboxEvent.attempts + 1,
            "last_error": (error or "")[:500] or None,
            "claimed_by": None,
            "claimed_at": None,
            "next_attempt_at": datetime.now(UTC) + timedelta(seconds=delay),
        }
        if max_attempts is not None:
            values["status"] = case(
                (OutboxEvent.attempts + 1 >= max_attempts, "failed"), else_="pending"
            )
        result = await self.db.execute(
            update(OutboxEvent)
            .where(
                OutboxEvent.id == event_id,
                OutboxEvent.claimed_by == claimed_by,
                OutboxEvent.status == "pending",
            )
            .values(**values)
            .returning(OutboxEvent.status)
        )
        return result.scalar_one_or_none() == "failed"

    async def release_unattempted(self, event_id: int, claimed_by: str) -> None:
        """Drop a claim without counting a failure (the drain ran out of time)."""
        await self.db.execute(
            update(OutboxEvent)
            .where(
                OutboxEvent.id == event_id,
                OutboxEvent.claimed_by == claimed_by,
                OutboxEvent.status == "pending",
            )
            .values(claimed_by=None, claimed_at=None)
        )
