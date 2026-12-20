"""shares: an owner's agent or skill shared with an organisation or a department

Revision ID: 0065
Revises: 0064
"""

import sqlalchemy as sa
from alembic import op

revision = "0065"
down_revision = "0064"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "shares",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("thing_id", sa.String(), nullable=False),
        sa.Column(
            "owner_id", sa.String(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("audience_kind", sa.String(), nullable=False),
        sa.Column("audience_id", sa.String(), nullable=False),
        sa.Column("level", sa.String(), nullable=False),
        sa.Column(
            "created_by",
            sa.String(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("kind IN ('agent','skill')", name="ck_shares_kind"),
        sa.CheckConstraint(
            "audience_kind IN ('organisation','department')", name="ck_shares_audience_kind"
        ),
        sa.CheckConstraint("level IN ('use','edit')", name="ck_shares_level"),
        sa.UniqueConstraint(
            "kind", "thing_id", "audience_kind", "audience_id", name="uq_shares_thing_audience"
        ),
    )
    op.create_index("ix_shares_owner_id", "shares", ["owner_id"])
    op.create_index("ix_shares_audience", "shares", ["audience_kind", "audience_id"])


def downgrade() -> None:
    op.drop_table("shares")
