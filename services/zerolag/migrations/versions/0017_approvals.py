"""approvals: approvals, approval_items, standing_permissions; tool_events status 'pending'

Revision ID: 0017
Revises: 0016
"""

import sqlalchemy as sa
from alembic import op

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "approvals",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("owner_id", sa.String(), nullable=False),
        sa.Column("agent_id", sa.String(), nullable=True),
        sa.Column("token_id", sa.String(), nullable=True),
        sa.Column("summary", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("dedupe_key", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("edited", sa.Boolean(), nullable=False),
        sa.CheckConstraint(
            "status IN ('pending','approved','partly_approved','rejected','expired','done')",
            name="ck_approvals_status",
        ),
        sa.ForeignKeyConstraint(["owner_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_approvals_owner_id_status", "approvals", ["owner_id", "status"])
    op.create_index("ix_approvals_agent_id_status", "approvals", ["agent_id", "status"])
    op.create_table(
        "approval_items",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("approval_id", sa.String(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("app", sa.String(), nullable=False),
        sa.Column("action", sa.String(), nullable=False),
        sa.Column("risk", sa.String(), nullable=False),
        sa.Column("label", sa.String(), nullable=False),
        sa.Column("args_ciphertext", sa.Text(), nullable=False),
        sa.Column("args_sha256", sa.String(), nullable=False),
        sa.Column("selected", sa.Boolean(), nullable=False),
        sa.Column("edited", sa.Boolean(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("result_json", sa.Text(), nullable=True),
        sa.Column("error", sa.String(), nullable=True),
        sa.CheckConstraint(
            "status IN ('pending','skipped','running','ok','error')",
            name="ck_approval_items_status",
        ),
        sa.CheckConstraint(
            "risk IN ('read','write','send','delete','pay')", name="ck_approval_items_risk"
        ),
        sa.ForeignKeyConstraint(["approval_id"], ["approvals.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("approval_id", "position", name="uq_approval_items_approval_position"),
    )
    op.create_table(
        "standing_permissions",
        sa.Column("owner_id", sa.String(), nullable=False),
        sa.Column("agent_id", sa.String(), nullable=False),
        sa.Column("app", sa.String(), nullable=False),
        sa.Column("action", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["owner_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("owner_id", "agent_id", "app", "action"),
    )
    op.drop_constraint("ck_tool_events_status", "tool_events", type_="check")
    op.create_check_constraint(
        "ck_tool_events_status", "tool_events", "status IN ('ok','error','refused','pending')"
    )


def downgrade() -> None:
    op.execute("UPDATE tool_events SET status = 'refused' WHERE status = 'pending'")
    op.drop_constraint("ck_tool_events_status", "tool_events", type_="check")
    op.create_check_constraint(
        "ck_tool_events_status", "tool_events", "status IN ('ok','error','refused')"
    )
    op.drop_table("standing_permissions")
    op.drop_table("approval_items")
    op.drop_index("ix_approvals_agent_id_status", table_name="approvals")
    op.drop_index("ix_approvals_owner_id_status", table_name="approvals")
    op.drop_table("approvals")
