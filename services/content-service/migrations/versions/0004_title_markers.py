"""title_markers: recap, intro and credits times of one uploaded version

Revision ID: 0004
Revises: 0003
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import ExcludeConstraint

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Trusted since PostgreSQL 13: the database owner may create it.
    op.execute("CREATE EXTENSION IF NOT EXISTS btree_gist")
    op.create_table(
        "title_markers",
        sa.Column("upload_id", sa.UUID(), nullable=False),
        sa.Column("kind", sa.String(length=8), nullable=False),
        sa.Column("start_ms", sa.Integer(), nullable=False),
        sa.Column("end_ms", sa.Integer(), nullable=True),
        sa.Column("updated_by", sa.UUID(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("kind IN ('recap', 'intro', 'credits')", name="ck_title_markers_kind"),
        sa.CheckConstraint("start_ms >= 0", name="ck_title_markers_start"),
        sa.CheckConstraint("end_ms > start_ms", name="ck_title_markers_end"),
        sa.CheckConstraint(
            "end_ms IS NOT NULL OR kind = 'credits'", name="ck_title_markers_open_end"
        ),
        ExcludeConstraint(
            (sa.column("upload_id"), "="),
            (sa.literal_column("int4range(start_ms, end_ms)"), "&&"),
            using="gist",
            name="ex_title_markers_no_overlap",
        ),
        sa.ForeignKeyConstraint(["upload_id"], ["title_versions.upload_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("upload_id", "kind"),
    )


def downgrade() -> None:
    # btree_gist stays: something else may use it by now.
    op.drop_table("title_markers")
