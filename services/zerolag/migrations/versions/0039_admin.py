"""Admin page: admin flag, disabled accounts, monthly limits, and the invites table

Revision ID: 0039
Revises: 0038
"""

import sqlalchemy as sa
from alembic import op

revision = "0039"
down_revision = "0038"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "users", sa.Column("is_admin", sa.Boolean(), server_default=sa.false(), nullable=False)
    )
    op.add_column("users", sa.Column("disabled_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("users", sa.Column("monthly_cap_usd", sa.Numeric(12, 6), nullable=True))
    op.create_table(
        "invites",
        sa.Column("email", sa.String(), primary_key=True),
        sa.Column("invited_by", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("removed_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_table("invites")
    op.drop_column("users", "monthly_cap_usd")
    op.drop_column("users", "disabled_at")
    op.drop_column("users", "is_admin")
