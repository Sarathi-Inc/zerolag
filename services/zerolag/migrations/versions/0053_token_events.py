"""The audit log of a personal token's calls

`token_events`: one row per call a token makes (the call, the agent, the outcome, the status;
never arguments or results), kept 90 days.

Revision ID: 0053
Revises: 0052
"""

import sqlalchemy as sa
from alembic import op

revision = "0053"
down_revision = "0052"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "token_events",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column(
            "token_id",
            sa.String(),
            sa.ForeignKey("personal_tokens.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "owner_id", sa.String(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("call", sa.String(60), nullable=False),
        sa.Column("project_id", sa.String(), nullable=True),
        sa.Column("outcome", sa.String(), nullable=False),
        sa.Column("status", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "outcome IN ('done','refused','requested','failed')", name="ck_token_events_outcome"
        ),
    )
    op.create_index(
        "ix_token_events_token_id_created_at", "token_events", ["token_id", "created_at"]
    )


def downgrade() -> None:
    op.drop_index("ix_token_events_token_id_created_at", table_name="token_events")
    op.drop_table("token_events")
