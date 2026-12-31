"""Skip markers: where the recap, the intro and the credits of one upload are."""

import uuid
from datetime import datetime

from sqlalchemy import (
    DDL,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    String,
    event,
    literal_column,
)
from sqlalchemy.dialects.postgresql import UUID, ExcludeConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models import Base


class TitleMarker(Base):
    """One range of one processed upload (``TitleVersion``).

    A new cut shifts every time, so times never carry over to another upload.
    ``end_ms`` is NULL only for credits that run to the end.
    """

    __tablename__ = "title_markers"

    upload_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("title_versions.upload_id", ondelete="CASCADE"),
        primary_key=True,
    )
    kind: Mapped[str] = mapped_column(String(8), primary_key=True)
    start_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    end_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    updated_by: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)

    __table_args__ = (
        CheckConstraint("kind IN ('recap', 'intro', 'credits')", name="ck_title_markers_kind"),
        CheckConstraint("start_ms >= 0", name="ck_title_markers_start"),
        CheckConstraint("end_ms > start_ms", name="ck_title_markers_end"),
        CheckConstraint("end_ms IS NOT NULL OR kind = 'credits'", name="ck_title_markers_open_end"),
        # Half-open ranges: an intro may start where the recap ends; NULL is unbounded.
        ExcludeConstraint(
            ("upload_id", "="),
            (literal_column("int4range(start_ms, end_ms)"), "&&"),
            using="gist",
            name="ex_title_markers_no_overlap",
        ),
    )


# gist needs btree_gist for the uuid column. The migration creates it too.
event.listen(
    TitleMarker.__table__,
    "before_create",
    DDL("CREATE EXTENSION IF NOT EXISTS btree_gist").execute_if(dialect="postgresql"),
)
