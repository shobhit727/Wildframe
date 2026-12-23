"""User-service child account models - linked to parent with verification flow."""

import uuid
from datetime import UTC, datetime

from sqlalchemy import Boolean, DateTime, Index, Integer, String, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models import Base


class ChildAccount(Base):
    """Child account linked to parent - parental consent workflow."""

    __tablename__ = "child_accounts"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    child_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    parent_user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), nullable=False, index=True
    )
    relationship: Mapped[str] = mapped_column(
        String(20), default="parent", nullable=False
    )  # parent, guardian
    parental_consent_verified: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    verification_method: Mapped[str] = mapped_column(
        String(50), default="email_otp", nullable=False
    )  # email_otp, document, credit_card
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Null until the child (or an admin) confirms the link; an unconfirmed link is pending.
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # The child's answer. Declined and blocked requests are kept (never shown to the child
    # again as new, indistinguishable from pending for the requester) so repeats can be limited.
    declined_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    decline_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    blocked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
        nullable=False,
    )

    __table_args__ = (
        Index("idx_child_parent", "parent_user_id", "child_user_id", unique=True),
        # A child has at most one CONFIRMED link. Pending requests are not unique per child, so
        # a stranger's unconfirmed request cannot block the real parent from linking.
        Index(
            "uq_child_confirmed_link",
            "child_user_id",
            unique=True,
            postgresql_where=text("confirmed_at IS NOT NULL"),
            sqlite_where=text("confirmed_at IS NOT NULL"),
        ),
    )
