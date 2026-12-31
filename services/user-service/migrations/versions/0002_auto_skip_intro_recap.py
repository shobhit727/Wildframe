"""user_preferences.auto_skip_intro_recap, off for everybody until they turn it on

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
    # The server default fills existing rows and inserts from the previous release.
    op.add_column(
        "user_preferences",
        sa.Column("auto_skip_intro_recap", sa.Boolean(), server_default=sa.false(), nullable=False),
    )


def downgrade() -> None:
    op.drop_column("user_preferences", "auto_skip_intro_recap")
