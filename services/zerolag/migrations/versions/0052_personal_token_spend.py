"""Spend carries the personal token that caused it

`assistant_jobs.personal_token_id` and `model_tokens.personal_token_id` name the personal
token whose task a job (and its model tokens) serves, so a token's own daily spending cap can
be counted and enforced.

Revision ID: 0052
Revises: 0051
"""

import sqlalchemy as sa
from alembic import op

revision = "0052"
down_revision = "0051"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "assistant_jobs",
        sa.Column(
            "personal_token_id",
            sa.String(),
            sa.ForeignKey(
                "personal_tokens.id", ondelete="SET NULL", name="fk_assistant_jobs_personal_token"
            ),
            nullable=True,
        ),
    )
    op.add_column(
        "model_tokens",
        sa.Column(
            "personal_token_id",
            sa.String(),
            sa.ForeignKey(
                "personal_tokens.id", ondelete="SET NULL", name="fk_model_tokens_personal_token"
            ),
            nullable=True,
        ),
    )
    op.create_index("ix_model_tokens_personal_token_id", "model_tokens", ["personal_token_id"])


def downgrade() -> None:
    op.drop_index("ix_model_tokens_personal_token_id", table_name="model_tokens")
    op.drop_column("model_tokens", "personal_token_id")
    op.drop_column("assistant_jobs", "personal_token_id")
