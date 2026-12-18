"""Use tokens for backends: a personal token made when the owner approves another token's
request names the token that asked for it (`requested_by_id`). Revoking or removing the asking
token leaves the use token as it is.

Revision ID: 0060
Revises: 0059
"""

import sqlalchemy as sa
from alembic import op

revision = "0060"
down_revision = "0059"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "personal_tokens",
        sa.Column(
            "requested_by_id",
            sa.String(),
            sa.ForeignKey("personal_tokens.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )


def downgrade() -> None:
    op.drop_column("personal_tokens", "requested_by_id")
