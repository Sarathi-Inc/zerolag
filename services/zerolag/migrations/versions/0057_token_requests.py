"""Confirmation requests a personal token makes, which the owner answers in Zerolag

`token_requests`: one row per request (the call, the agent, what it acts on, a plain summary,
its status and outcome).

Revision ID: 0057
Revises: 0056
"""

import sqlalchemy as sa
from alembic import op

revision = "0057"
down_revision = "0056"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "token_requests",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column(
            "token_id",
            sa.String(),
            sa.ForeignKey("personal_tokens.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "owner_id",
            sa.String(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "project_id",
            sa.String(),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("call", sa.String(60), nullable=False),
        sa.Column("summary", sa.String(200), nullable=False),
        sa.Column("pin_json", sa.JSON(), nullable=False),
        sa.Column("payload_json", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("result_json", sa.JSON(), nullable=True),
        sa.Column("error", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('pending','approving','approved','declined','expired','stale','failed')",
            name="ck_token_requests_status",
        ),
    )
    op.create_index(
        "ix_token_requests_owner_id_status_created_at",
        "token_requests",
        ["owner_id", "status", "created_at"],
    )
    op.create_index(
        "ix_token_requests_token_id_created_at", "token_requests", ["token_id", "created_at"]
    )


def downgrade() -> None:
    op.drop_index("ix_token_requests_token_id_created_at", table_name="token_requests")
    op.drop_index("ix_token_requests_owner_id_status_created_at", table_name="token_requests")
    op.drop_table("token_requests")
