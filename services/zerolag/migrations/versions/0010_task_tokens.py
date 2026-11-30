"""task tokens: per-token tool-call cap and the long-running flag

Revision ID: 0010
Revises: 0009
"""

import sqlalchemy as sa
from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("model_tokens", sa.Column("max_tool_calls", sa.Integer(), nullable=True))
    op.add_column(
        "model_tokens",
        sa.Column("long_running", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    op.drop_column("model_tokens", "long_running")
    op.drop_column("model_tokens", "max_tool_calls")
