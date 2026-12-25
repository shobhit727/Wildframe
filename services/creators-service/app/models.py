import uuid

"""Creators service models."""

from datetime import UTC, datetime
from decimal import Decimal
from enum import Enum
from uuid import uuid4

from sqlalchemy import (
    DDL,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Numeric,
    Index,
    Integer,
    String,
    UniqueConstraint,
    event,
)
from sqlalchemy import Enum as SQLEnum
from sqlalchemy.dialects.postgresql import JSON, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    """SQLAlchemy 2.0 declarative base (mypy-friendly vs declarative_base())."""


class CreatorSuspendedError(Exception):
    """Raised when an operation is attempted on a suspended creator."""


class KYCStatus(str, Enum):
    """KYC verification status for a creator account."""

    PENDING = "pending"
    VERIFIED = "verified"
    REJECTED = "rejected"
    SUSPENDED = "suspended"


class MilestoneStatus(str, Enum):
    """Lifecycle status of a milestone."""

    DRAFT = "draft"
    FUNDING = "funding"
    COMPLETED = "completed"
    KILLED = "killed"


class TrancheStatus(str, Enum):
    """Lifecycle status of a milestone tranche."""

    LOCKED = "locked"
    RELEASED = "released"
    ROLLED_BACK = "rolled_back"


class PayoutStatus(str, Enum):
    """Lifecycle status of a payout ledger entry."""

    ACCRUED = "accrued"
    TRANSFERRED = "transferred"
    FAILED = "failed"


class CreatorAccount(Base):
    """A creator's onboarding + KYC + Stripe Connect link.

    One row per onboarded creator. user_id is the API-gateway identity id.
    """

    __tablename__ = "creator_accounts"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), nullable=False, unique=True, index=True
    )
    display_name: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    bio: Mapped[str] = mapped_column(String(2000), nullable=False, default="")
    region_code: Mapped[str] = mapped_column(String(8), nullable=False, default="US")
    currency: Mapped[str] = mapped_column(String(8), nullable=False, default="USD")
    stripe_connect_account_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    kyc_status: Mapped[KYCStatus] = mapped_column(
        SQLEnum(KYCStatus), default=KYCStatus.PENDING, nullable=False
    )
    kyc_verified_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=lambda: datetime.now(UTC).replace(tzinfo=None)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        default=lambda: datetime.now(UTC).replace(tzinfo=None),
        onupdate=lambda: datetime.now(UTC).replace(tzinfo=None),
    )


class EffectiveFloor(Base):
    """Per-creator living-wage floor (per finished minute, in payout currency).

    History is preserved by inserting each adjustment with a later
    effective_from; get_floor_for_creator returns the latest by effective_from.
    """

    __tablename__ = "effective_floors"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    creator_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    per_minute_amount: Mapped[Decimal] = mapped_column(Numeric(20, 8), nullable=False)
    currency: Mapped[str] = mapped_column(String(8), nullable=False, default="USD")
    effective_from: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=lambda: datetime.now(UTC).replace(tzinfo=None)
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=lambda: datetime.now(UTC).replace(tzinfo=None)
    )
    last_adjusted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    reason: Mapped[str | None] = mapped_column(String(500), nullable=True)

    __table_args__ = (CheckConstraint("per_minute_amount >= 0", name="ck_floor_non_negative"),)


class CreatorPoolBalance(Base):
    """Running balance of a creator's accrued + contributed pool cents.

    accrued_cents: pool top-ups the creator has received (below-floor support).
    contributed_cents: creator's contributions into the pool (when above floor).
    """

    __tablename__ = "creator_pool_balances"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    creator_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), nullable=False, unique=True, index=True
    )
    accrued_cents: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    contributed_cents: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_payout_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    __table_args__ = (
        CheckConstraint("accrued_cents >= 0", name="ck_pool_accrued_non_negative"),
        CheckConstraint("contributed_cents >= 0", name="ck_pool_contrib_non_negative"),
    )


class Milestone(Base):
    """A funded creator commitment with a kill clause.

    Tranches release 10/20/30/40 (see MilestoneTranche). Killing a milestone
    rolls back every non-released tranche in one transaction; released tranches
    stay released — that is the capital protection guarantee.
    """

    __tablename__ = "milestones"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    creator_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    status: Mapped[MilestoneStatus] = mapped_column(
        SQLEnum(MilestoneStatus),
        default=MilestoneStatus.DRAFT,
        nullable=False,
    )
    total_cents: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    currency: Mapped[str] = mapped_column(String(8), nullable=False, default="USD")
    goal: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    kill_reason: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=lambda: datetime.now(UTC).replace(tzinfo=None)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        default=lambda: datetime.now(UTC).replace(tzinfo=None),
        onupdate=lambda: datetime.now(UTC).replace(tzinfo=None),
    )


class MilestoneTranche(Base):
    """A single funding tranche of a milestone.

    threshold is the percentage gate (10/20/30/40). Unique per milestone so a
    milestone cannot have two tranches at the same threshold.
    """

    __tablename__ = "milestone_tranches"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    milestone_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    threshold: Mapped[int] = mapped_column(Integer, nullable=False)
    amount_cents: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status: Mapped[TrancheStatus] = mapped_column(
        SQLEnum(TrancheStatus), default=TrancheStatus.LOCKED, nullable=False
    )
    release_condition: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    released_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    __table_args__ = (
        UniqueConstraint("milestone_id", "threshold", name="uq_tranche_milestone_threshold"),
    )


class PayoutLedger(Base):
    """Idempotent payout ledger.

    One row per (creator, period) keyed by a unique idempotency_key. A retried
    payout / retried webhook must never double-pay; the unique constraint is the
    last line of defense.
    """

    __tablename__ = "payout_ledger"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    creator_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    idempotency_key: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)
    period_start: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    period_end: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    view_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    floor_cents: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    pool_topup_cents: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    share_cents: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    stripe_fee_cents: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    net_cents: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    stripe_transfer_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    status: Mapped[PayoutStatus] = mapped_column(
        SQLEnum(PayoutStatus), default=PayoutStatus.ACCRUED, nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=lambda: datetime.now(UTC).replace(tzinfo=None)
    )

    __table_args__ = (
        CheckConstraint("floor_cents >= 0", name="ck_ledger_floor_non_negative"),
        CheckConstraint("pool_topup_cents >= 0", name="ck_ledger_pool_non_negative"),
        CheckConstraint("share_cents >= 0", name="ck_ledger_share_non_negative"),
        Index("ix_ledger_creator_period", "creator_id", "period_start", "period_end", unique=True),
    )


class CreatorPayout(Base):
    """Payout schedule for a creator (net-30, net-45, etc.)."""

    __tablename__ = "creator_payouts"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    creator_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    amount_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), default="USD", nullable=False)
    schedule: Mapped[str] = mapped_column(
        String(10), default="net-30", nullable=False
    )  # net-30, net-45, net-60
    stripe_transfer_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    tax_withheld_cents: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    status: Mapped[str] = mapped_column(
        String(20), default="pending", nullable=False
    )  # pending, paid, failed, disputed
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False
    )

    __table_args__ = (Index("idx_payout_creator_schedule", "creator_id", "schedule"),)


class CreatorOnboarding(Base):
    """Creator onboarding record - KYC, Stripe Connect, tax forms, living wage."""

    __tablename__ = "creator_onboarding"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), nullable=False, index=True, unique=True
    )
    kyc_status: Mapped[str] = mapped_column(
        String(20), default="pending", nullable=False
    )  # pending, verified, rejected
    kyc_type: Mapped[str] = mapped_column(String(20), nullable=False)  # individual, entity
    stripe_account_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    tax_form_type: Mapped[str | None] = mapped_column(String(20), nullable=True)  # W-8BEN, W-9, GST
    tax_form_verified: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    bank_verified: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    contract_version: Mapped[str] = mapped_column(String(20), default="1.0.0", nullable=False)
    living_wage_cents: Mapped[int] = mapped_column(default=0, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False
    )

    __table_args__ = (Index("idx_onboarding_user", "user_id"),)


class CreatorCommerce(Base):
    """Creator commerce record - payout destination and tax info."""

    __tablename__ = "creator_commerce"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    creator_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), nullable=False, index=True, unique=True
    )
    payout_destination_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    stripe_account_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    tax_id: Mapped[str | None] = mapped_column(String(50), nullable=True)
    default_currency: Mapped[str] = mapped_column(String(3), default="USD", nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
        nullable=False,
    )

    __table_args__ = (Index("idx_commerce_creator", "creator_id"),)


class InboundEventStatus(str, Enum):
    """Processing status of an inbound event from another service."""

    PENDING = "pending"
    PROCESSED = "processed"
    FAILED = "failed"


class InboundEvent(Base):
    """Inbound event from another service (e.g., moderation.creator.suspended).

    Events are written to this table by a consumer worker (polling or Kafka).
    The event_key enables idempotent processing - each event is processed exactly once.
    """

    __tablename__ = "inbound_events"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    topic: Mapped[str] = mapped_column(String(127), nullable=False, index=True)
    event_key: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)
    payload: Mapped[dict] = mapped_column(JSON, nullable=False)
    status: Mapped[InboundEventStatus] = mapped_column(
        SQLEnum(InboundEventStatus), default=InboundEventStatus.PENDING, nullable=False, index=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=lambda: datetime.now(UTC).replace(tzinfo=None)
    )
    processed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    __table_args__ = (Index("ix_inbound_status_created", "status", "created_at"),)


class InvitationStatus(str, Enum):
    """Where an account's contract stands. Only ``active`` may upload."""

    ACTIVE = "active"
    SUSPENDED = "suspended"
    ENDED = "ended"


class CreatorInvitation(Base):
    """An admin's invitation of one account, backed by a contract.

    Studios and professional creators are contracted off platform; without a
    row here an account can neither become a creator nor upload.
    """

    __tablename__ = "creator_invitations"

    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    contract_reference: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[InvitationStatus] = mapped_column(
        SQLEnum(InvitationStatus), default=InvitationStatus.ACTIVE, nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=lambda: datetime.now(UTC).replace(tzinfo=None)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        default=lambda: datetime.now(UTC).replace(tzinfo=None),
        onupdate=lambda: datetime.now(UTC).replace(tzinfo=None),
    )


class CreatorAccessEvent(Base):
    """Audit trail: who invited, suspended or ended an account, and when."""

    __tablename__ = "creator_access_events"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    actor_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    contract_reference: Mapped[str] = mapped_column(String(255), nullable=False)
    reason: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=lambda: datetime.now(UTC).replace(tzinfo=None)
    )


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class StudioStatus(str, Enum):
    """``pending`` has no contract yet; only ``active`` may change titles or money."""

    PENDING = "pending"
    ACTIVE = "active"
    SUSPENDED = "suspended"
    ENDED = "ended"


class StudioRole(str, Enum):
    OWNER = "owner"
    PUBLISHER = "publisher"
    UPLOADER = "uploader"
    ANALYST = "analyst"
    FINANCE = "finance"


class MemberStatus(str, Enum):
    ACTIVE = "active"
    REMOVED = "removed"


class Studio(Base):
    """The contract party. A professional working alone is a studio of one.

    The id of the studio a staff invitation creates is its first owner's user id.
    """

    __tablename__ = "studios"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    name: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    country: Mapped[str] = mapped_column(String(8), nullable=False, default="")
    status: Mapped[StudioStatus] = mapped_column(
        SQLEnum(StudioStatus), default=StudioStatus.PENDING, nullable=False
    )
    contract_reference: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    kms_key_arn: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    #: The studio's own choice to require a second approval for release and bank changes.
    two_person_approval: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_now, onupdate=_now)


class StudioMember(Base):
    __tablename__ = "studio_members"

    studio_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("studios.id"), primary_key=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, index=True)
    role: Mapped[StudioRole] = mapped_column(SQLEnum(StudioRole), nullable=False)
    all_titles: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    status: Mapped[MemberStatus] = mapped_column(
        SQLEnum(MemberStatus), default=MemberStatus.ACTIVE, nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_now, onupdate=_now)


class StudioTitleGrant(Base):
    """One title a member without ``all_titles`` may work on."""

    __tablename__ = "studio_title_grants"

    studio_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("studios.id"), primary_key=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    content_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)


class StudioInvitation(Base):
    """An owner's invitation of one address. Only hashes are stored."""

    __tablename__ = "studio_invitations"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    studio_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("studios.id"), nullable=False, index=True
    )
    email_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    role: Mapped[StudioRole] = mapped_column(SQLEnum(StudioRole), nullable=False)
    all_titles: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    invited_by: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)


class StudioAuditEvent(Base):
    """What happened in a studio. Rows are only ever added."""

    __tablename__ = "studio_audit_events"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    studio_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    actor_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    object_type: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    object_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    outcome: Mapped[str] = mapped_column(String(16), nullable=False, default="ok")
    source_ip: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)

    __table_args__ = (Index("ix_studio_audit_studio_created", "studio_id", "created_at"),)


AUDIT_APPEND_ONLY_DDL = (
    """CREATE OR REPLACE FUNCTION studio_audit_events_append_only() RETURNS trigger
    LANGUAGE plpgsql AS $$ BEGIN
    RAISE EXCEPTION 'studio_audit_events is append only';
    END $$""",
    """CREATE TRIGGER studio_audit_events_append_only
    BEFORE UPDATE OR DELETE ON studio_audit_events
    FOR EACH ROW EXECUTE FUNCTION studio_audit_events_append_only()""",
)
for _statement in AUDIT_APPEND_ONLY_DDL:
    event.listen(
        StudioAuditEvent.__table__,
        "after_create",
        DDL(_statement).execute_if(dialect="postgresql"),
    )
