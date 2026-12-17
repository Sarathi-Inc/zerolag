"""Builder turns a personal token starts, run in the background

`builder_turns`: one row per turn (its sealed message, status, where it began and how it
ended), so a token can poll for the builder's reply.

Revision ID: 0055
Revises: 0054
"""

import sqlalchemy as sa
from alembic import op

revision = "0055"
down_revision = "0054"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "builder_turns",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column(
            "project_id",
            sa.String(),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("owner_id", sa.String(), nullable=False),
        sa.Column(
            "token_id",
            sa.String(),
            sa.ForeignKey("personal_tokens.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("input_json", sa.String(), nullable=False),
        sa.Column("idempotency_key", sa.String(), nullable=True),
        sa.Column("messages_before", sa.Integer(), nullable=False),
        sa.Column("plan_before", sa.Integer(), nullable=True),
        sa.Column("error", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('queued','running','done','failed')", name="ck_builder_turns_status"
        ),
        sa.UniqueConstraint("token_id", "idempotency_key", name="uq_builder_turns_token_id_idem"),
    )
    op.create_index("ix_builder_turns_owner_id", "builder_turns", ["owner_id"])
    op.create_index("ix_builder_turns_project_id_status", "builder_turns", ["project_id", "status"])
    op.create_index(
        "ix_builder_turns_token_id_created_at", "builder_turns", ["token_id", "created_at"]
    )


def downgrade() -> None:
    op.drop_index("ix_builder_turns_token_id_created_at", table_name="builder_turns")
    op.drop_index("ix_builder_turns_project_id_status", table_name="builder_turns")
    op.drop_index("ix_builder_turns_owner_id", table_name="builder_turns")
    op.drop_table("builder_turns")
