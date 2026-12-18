"""Use tokens on agent addresses: a deployed agent's own key is also kept sealed
(`agent_runtimes.agent_key_sealed`), so the agent proxy can hand it to the container in place of
a use token. Deployments made before this have none until their next deploy.

Revision ID: 0061
Revises: 0060
"""

import sqlalchemy as sa
from alembic import op

revision = "0061"
down_revision = "0060"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("agent_runtimes", sa.Column("agent_key_sealed", sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column("agent_runtimes", "agent_key_sealed")
