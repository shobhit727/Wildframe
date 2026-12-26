"""Account deletion requests and data exports (docs/runbooks/account-deletion.md)."""

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import JSON, DateTime, Index, Integer, String
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from . import Base


class ErasureRequest(Base):
    """One row per account. Once it runs, it is also the deletion ledger that is
    replayed after a backup restore, so it holds ids and counts only."""

    __tablename__ = "erasure_requests"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, unique=True)
    # scheduled -> cancelled, or scheduled -> running -> completed
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    execute_after: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    publish_after: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    answers: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # The subscription: renewal stopped while scheduled, ended once running.
    billing_next_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    billing_failing_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    billing_ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (Index("idx_erasure_status_due", "status", "execute_after"),)


class DataExport(Base):
    """The newest export of one account, kept until ``expires_at``."""

    __tablename__ = "data_exports"

    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    parts: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
