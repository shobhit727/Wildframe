"""Database table for data processors (vendors that handle personal data). The name processors is
also checked by /ready in main.py.
Changing a column needs a migration. Not used by any mounted route yet.
"""

import uuid
from datetime import UTC, datetime

from sqlalchemy import DateTime, String
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


# One data processor: name, link to its data processing agreement and the status of a vendor change.
class Processor(Base):
    __tablename__ = "processors"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    dpa_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    vendor_change_status: Mapped[str] = mapped_column(String(20), default="pending", nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False
    )
