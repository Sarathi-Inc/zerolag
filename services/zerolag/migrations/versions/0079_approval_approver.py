"""Approvals on a colleague's shared connection (Level 10, plan 4): `connection_id` pins the
card to the shared connection it asks about, and `approver_id` names who answers it (the
share's named approver, else the connection's owner), never the person who asked. Both are
NULL for every other card, and for cards made before this. Plain strings, no foreign keys:
a card outlives a disconnect or a deleted account and then simply expires. The downgrade
drops them.

Revision ID: 0079
Revises: 0078
"""

import sqlalchemy as sa
from alembic import op

revision = "0079"
down_revision = "0078"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("approvals", sa.Column("connection_id", sa.String(), nullable=True))
    op.add_column("approvals", sa.Column("approver_id", sa.String(), nullable=True))
    op.create_index("ix_approvals_approver_id_status", "approvals", ["approver_id", "status"])


def downgrade() -> None:
    op.drop_index("ix_approvals_approver_id_status", table_name="approvals")
    op.drop_column("approvals", "approver_id")
    op.drop_column("approvals", "connection_id")
