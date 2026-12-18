"""Approvals in the integrated app: an approval answered by a use token records who answered it,
as "{token name} · {approver}" (`approvals.decided_via`). The Studio's decisions leave it empty.

Revision ID: 0062
Revises: 0061
"""

import sqlalchemy as sa
from alembic import op

revision = "0062"
down_revision = "0061"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("approvals", sa.Column("decided_via", sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column("approvals", "decided_via")
