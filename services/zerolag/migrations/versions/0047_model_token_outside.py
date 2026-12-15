"""Model tokens of outside callers' jobs are marked, so an agent's per-minute counts are kept
apart for outside and own work

Revision ID: 0047
Revises: 0046
"""

import sqlalchemy as sa
from alembic import op

revision = "0047"
down_revision = "0046"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "model_tokens",
        sa.Column("outside", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.execute(
        "UPDATE model_tokens SET outside = true WHERE purpose = 'assistant_outside' OR id IN "
        "(SELECT token_id FROM assistant_jobs WHERE outside AND token_id IS NOT NULL)"
    )


def downgrade() -> None:
    op.drop_column("model_tokens", "outside")
