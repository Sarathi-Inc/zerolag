"""Shares learn two kinds (Level 10, plan 4): a memory fact, shared for use only, and an app
connection, shared at read, draft or act, with an optional approver (`approver_id`, connection
shares only; NULL is the owner, and a deleted approver becomes NULL). Person shares stay agent
and skill at edit (`ck_shares_person_edit` is unchanged). The downgrade drops the new shares.

Revision ID: 0076
Revises: 0075
"""

import sqlalchemy as sa
from alembic import op

revision = "0076"
down_revision = "0075"
branch_labels = None
depends_on = None

KINDS = "kind IN ('agent','skill','memory','connection')"
LEVELS = (
    "(kind IN ('agent','skill') AND level IN ('use','edit'))"
    " OR (kind = 'memory' AND level = 'use')"
    " OR (kind = 'connection' AND level IN ('read','draft','act'))"
)


def upgrade() -> None:
    op.drop_constraint("ck_shares_kind", "shares", type_="check")
    op.drop_constraint("ck_shares_level", "shares", type_="check")
    op.create_check_constraint("ck_shares_kind", "shares", KINDS)
    op.create_check_constraint("ck_shares_level", "shares", LEVELS)
    op.add_column(
        "shares",
        sa.Column(
            "approver_id",
            sa.String(),
            sa.ForeignKey("users.id", ondelete="SET NULL", name="shares_approver_id_fkey"),
            nullable=True,
        ),
    )
    op.create_check_constraint(
        "ck_shares_approver", "shares", "approver_id IS NULL OR kind = 'connection'"
    )


def downgrade() -> None:
    op.execute("DELETE FROM shares WHERE kind IN ('memory','connection')")
    op.drop_constraint("ck_shares_approver", "shares", type_="check")
    op.drop_column("shares", "approver_id")  # its foreign key goes with it
    op.drop_constraint("ck_shares_kind", "shares", type_="check")
    op.drop_constraint("ck_shares_level", "shares", type_="check")
    op.create_check_constraint("ck_shares_kind", "shares", "kind IN ('agent','skill')")
    op.create_check_constraint("ck_shares_level", "shares", "level IN ('use','edit')")
