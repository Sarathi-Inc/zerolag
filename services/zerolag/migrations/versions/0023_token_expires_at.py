"""model_tokens.expires_at

A token's own hard end, on top of its purpose's TTL. A browser run's token (its `browser`
token, or the `agent` token an agent's run gets) ends at the run's minutes plus 5.

Revision ID: 0023
Revises: 0022
"""

import sqlalchemy as sa
from alembic import op

revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "model_tokens", sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("model_tokens", "expires_at")
