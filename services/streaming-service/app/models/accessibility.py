"""Accessibility settings per title (captions, audio description, keyboard navigation), stored in
the streaming database."""

import uuid
from datetime import UTC, datetime

from sqlalchemy import Boolean, DateTime
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


# One row of accessibility settings for a title: captions on by default, audio description off by
# default.
class AccessibilityConfig(Base):
    __tablename__ = "accessibility_configs"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    content_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    captions_enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    audio_description: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    keyboard_nav: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False
    )
