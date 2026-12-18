"""Approvals in the integrated app: an approval answered by a use token records who answered it,
as "{token name} · {approver}" (`approvals.decided_via`, at most 200 characters). The Studio's
decisions leave it empty. The token's audit event of that answer names the approver too
(`token_events.detail`, at most 200 characters; empty for every other call).

Revision ID: 0063
Revises: 0062
"""

import sqlalchemy as sa
from alembic import op

revision = "0063"
down_revision = "0062"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("approvals", sa.Column("decided_via", sa.String(200), nullable=True))
    op.add_column("token_events", sa.Column("detail", sa.String(200), nullable=True))


def downgrade() -> None:
    op.drop_column("token_events", "detail")
    op.drop_column("approvals", "decided_via")
