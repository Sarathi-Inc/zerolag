"""App calls record the connection they used (Level 10, plan 4): `connection_id` and
`connection_owner_id`, in whose name the call ran. `owner_id` stays the person who made it, so
a call through a colleague's shared connection names both. Both are NULL for calls made before
this, and for calls refused before a connection was found. The downgrade drops them.

Revision ID: 0080
Revises: 0079
"""

import sqlalchemy as sa
from alembic import op

revision = "0080"
down_revision = "0079"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("app_calls", sa.Column("connection_id", sa.String(), nullable=True))
    op.add_column("app_calls", sa.Column("connection_owner_id", sa.String(), nullable=True))
    op.create_index(
        "ix_app_calls_connection_id_created_at", "app_calls", ["connection_id", "created_at"]
    )


def downgrade() -> None:
    op.drop_index("ix_app_calls_connection_id_created_at", table_name="app_calls")
    op.drop_column("app_calls", "connection_owner_id")
    op.drop_column("app_calls", "connection_id")
