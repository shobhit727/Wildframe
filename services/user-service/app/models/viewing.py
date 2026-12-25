"""Viewing profiles inside one paid adult account (ADR-0024)."""

import uuid
from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import CheckConstraint, DateTime, Index, Integer, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models import Base

MAX_PROFILES = 5


def _now() -> datetime:
    return datetime.now(UTC)


class ViewingProfile(Base):
    __tablename__ = "viewing_profiles"
    __table_args__ = (
        # A live profile holds one of five slots, so the database enforces the
        # limit even when two requests create at once. Deleted rows hold none.
        UniqueConstraint("account_user_id", "slot", name="uq_viewing_profiles_slot"),
        CheckConstraint(f"slot BETWEEN 1 AND {MAX_PROFILES}", name="ck_viewing_profiles_slot"),
        CheckConstraint("kind IN ('adult', 'teen')", name="ck_viewing_profiles_kind"),
        CheckConstraint(
            "status IN ('active', 'locked', 'deleted')", name="ck_viewing_profiles_status"
        ),
        Index("idx_viewing_profiles_account", "account_user_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    account_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    slot: Mapped[int | None] = mapped_column(Integer, nullable=True)
    kind: Mapped[str] = mapped_column(String(10), nullable=False)
    name: Mapped[str] = mapped_column(String(50), nullable=False)
    avatar_key: Mapped[str | None] = mapped_column(String(50), nullable=True)
    # Teen profiles only. The day of birth is never stored.
    birth_year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    birth_month: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # The account holder's own, lower limit. The age itself is computed on read.
    age_limit: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(String(10), nullable=False, default="active")
    # Raised by every change that must end tokens already issued for the profile.
    token_version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_country: Mapped[str | None] = mapped_column(String(2), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, onupdate=_now
    )


class AccountPin(Base):
    """One PIN per account. The row is also what account-wide changes lock."""

    __tablename__ = "account_pins"

    account_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    pin_hash: Mapped[str | None] = mapped_column(String(255), nullable=True)
    failed_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    lockouts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AdultEvidence(Base):
    """What shows the account holder is an adult. Never card numbers or documents."""

    __tablename__ = "adult_evidence"
    __table_args__ = (Index("idx_adult_evidence_account", "account_user_id"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    account_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    method: Mapped[str] = mapped_column(String(30), nullable=False)
    source_ref: Mapped[str | None] = mapped_column(String(255), nullable=True)
    country: Mapped[str | None] = mapped_column(String(2), nullable=True)
    obtained_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now
    )
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class GuardianDeclaration(Base):
    __tablename__ = "guardian_declarations"
    __table_args__ = (Index("idx_guardian_declarations_account", "account_user_id"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    profile_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    account_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    text_version: Mapped[str] = mapped_column(String(20), nullable=False)
    country: Mapped[str] = mapped_column(String(2), nullable=False)
    method: Mapped[str] = mapped_column(String(30), nullable=False)
    given_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now
    )
    withdrawn_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
