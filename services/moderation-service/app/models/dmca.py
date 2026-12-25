"""Copyright notices, official orders, their audit trail and outgoing messages.

Nothing here is ever deleted: a takedown hides a title and can be undone.

Notice status:

    pending → accepted → countered → restored
          ↘ rejected            ↘ court → restored
"""

import uuid
from datetime import UTC, datetime
from enum import Enum

from sqlalchemy import DateTime, Index, Integer, String, Text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class NoticeStatus(str, Enum):
    PENDING = "pending"
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    COUNTERED = "countered"
    COURT = "court"
    RESTORED = "restored"


# The title stays hidden in these states.
HIDING = (NoticeStatus.ACCEPTED.value, NoticeStatus.COUNTERED.value, NoticeStatus.COURT.value)


def _now() -> datetime:
    return datetime.now(UTC)


def new_receipt() -> str:
    return f"CN-{uuid.uuid4().hex[:12].upper()}"


def _id() -> Mapped[uuid.UUID]:
    return mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)


def _when(nullable: bool = True) -> Mapped[datetime | None]:
    return mapped_column(DateTime(timezone=True), nullable=nullable)


class DMCATakedown(Base):
    """One copyright notice about one title, and what became of it."""

    __tablename__ = "dmca_takedowns"

    id: Mapped[uuid.UUID] = _id()
    content_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    reporter_email: Mapped[str] = mapped_column(String(255), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="pending", nullable=False)
    counter_notice: Mapped[str | None] = mapped_column(Text, nullable=True)
    repeat_infringer_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, onupdate=_now, nullable=False
    )

    # The person who sent the notice. Staff only.
    receipt: Mapped[str | None] = mapped_column(String(20), default=new_receipt)
    claimant_name: Mapped[str | None] = mapped_column(Text)
    claimant_address: Mapped[str | None] = mapped_column(Text)
    signature: Mapped[str | None] = mapped_column(Text)
    country: Mapped[str | None] = mapped_column(String(2))
    work_description: Mapped[str | None] = mapped_column(Text)

    # Resolved from content-service when the notice arrives, never from the body.
    creator_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), index=True)

    decided_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    decided_at: Mapped[datetime | None] = _when()
    decision_reason: Mapped[str | None] = mapped_column(Text)

    counter_name: Mapped[str | None] = mapped_column(Text)
    counter_address: Mapped[str | None] = mapped_column(Text)
    counter_filed_at: Mapped[datetime | None] = _when()
    restore_due_at: Mapped[datetime | None] = _when()
    court_reference: Mapped[str | None] = mapped_column(Text)
    restored_at: Mapped[datetime | None] = _when()

    __table_args__ = (
        Index("idx_dmca_content", "content_id"),
        Index("idx_dmca_status", "status"),
        Index("uq_dmca_receipt", "receipt", unique=True),
    )


class NoticeEvent(Base):
    """Append-only audit trail for notices and official orders."""

    __tablename__ = "notice_events"

    id: Mapped[uuid.UUID] = _id()
    subject_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    action: Mapped[str] = mapped_column(String(40), nullable=False)
    # None for the signed-out sender and for the restore job.
    actor_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    detail: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, nullable=False
    )


class NoticeMessage(Base):
    """An e-mail or in-app message waiting for notification-service."""

    __tablename__ = "notice_messages"

    id: Mapped[uuid.UUID] = _id()
    email_address: Mapped[str | None] = mapped_column(String(255))
    user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    title: Mapped[str] = mapped_column(Text, nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    next_attempt_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, nullable=False
    )
    sent_at: Mapped[datetime | None] = _when()
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, nullable=False
    )

    __table_args__ = (Index("idx_notice_messages_due", "sent_at", "next_attempt_at"),)


class OfficialOrder(Base):
    """An order from a court or authority, each with its own deadline."""

    __tablename__ = "official_orders"

    id: Mapped[uuid.UUID] = _id()
    reference: Mapped[str] = mapped_column(Text, nullable=False)
    authority: Mapped[str] = mapped_column(Text, nullable=False)
    country: Mapped[str] = mapped_column(String(2), nullable=False)
    content_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    instructions: Mapped[str] = mapped_column(Text, nullable=False)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    deadline_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(String(10), default="open", nullable=False)
    outcome: Mapped[str | None] = mapped_column(Text)
    title_hidden: Mapped[bool] = mapped_column(default=False, nullable=False)
    completed_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    completed_at: Mapped[datetime | None] = _when()
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, nullable=False
    )

    __table_args__ = (Index("idx_official_orders_due", "status", "deadline_at"),)
