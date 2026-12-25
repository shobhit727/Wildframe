"""content.studio_id: the studio that owns a title

Nullable, and left empty for existing titles: studios live in the creators
database.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-25
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("content", sa.Column("studio_id", sa.UUID(), nullable=True))
    op.create_index(op.f("ix_content_studio_id"), "content", ["studio_id"])


def downgrade() -> None:
    op.drop_index(op.f("ix_content_studio_id"), table_name="content")
    op.drop_column("content", "studio_id")
