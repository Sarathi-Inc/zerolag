"""Who pays for follow-up work (Level 10, 2c): `prd_versions.payer_id` is the co-editor who
approved a plan version and `builds.payer_id` the co-editor who started a build, so work that
starts later (a rebuild check the watcher starts, an AI employee's tests, a team build's
members) is on their account. NULL is the owner's, and a payer whose account is deleted becomes NULL.

Revision ID: 0075
Revises: 0074
"""

import sqlalchemy as sa
from alembic import op

revision = "0075"
down_revision = "0074"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for table in ("prd_versions", "builds"):
        op.add_column(
            table,
            sa.Column(
                "payer_id",
                sa.String(),
                sa.ForeignKey("users.id", ondelete="SET NULL", name=f"{table}_payer_id_fkey"),
                nullable=True,
            ),
        )


def downgrade() -> None:
    for table in ("builds", "prd_versions"):
        op.drop_column(table, "payer_id")  # its foreign key goes with it
