"""upload_sessions: the title and episode an upload is for

Revision ID: 0002
Revises: 0001
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("upload_sessions", sa.Column("content_id", sa.UUID(), nullable=True))
    op.add_column("upload_sessions", sa.Column("episode_id", sa.UUID(), nullable=True))


def downgrade() -> None:
    op.drop_column("upload_sessions", "episode_id")
    op.drop_column("upload_sessions", "content_id")
