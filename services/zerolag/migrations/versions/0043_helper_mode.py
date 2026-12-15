"""Helper mode: helper threads, actors on jobs and tokens, approvals, the helper allowance

Revision ID: 0043
Revises: 0042
"""

import sqlalchemy as sa
from alembic import op

revision = "0043"
down_revision = "0042"
branch_labels = None
depends_on = None


def _user_fk(ondelete: str) -> sa.ForeignKey:
    return sa.ForeignKey("users.id", ondelete=ondelete)


def upgrade() -> None:
    op.add_column(
        "assistant_threads", sa.Column("helper_user_id", sa.String(), _user_fk("CASCADE"))
    )
    op.drop_index("uq_assistant_threads_employee_chat", table_name="assistant_threads")
    op.create_index(
        "uq_assistant_threads_employee_chat",
        "assistant_threads",
        ["agent_id"],
        unique=True,
        postgresql_where=sa.text(
            "agent_id IS NOT NULL AND routine_id IS NULL AND NOT outside "
            "AND helper_user_id IS NULL AND archived_at IS NULL"
        ),
    )
    op.create_index(
        "uq_assistant_threads_helper_chat",
        "assistant_threads",
        ["agent_id", "helper_user_id"],
        unique=True,
        postgresql_where=sa.text("helper_user_id IS NOT NULL AND archived_at IS NULL"),
    )
    op.add_column("assistant_jobs", sa.Column("actor_user_id", sa.String(), _user_fk("SET NULL")))
    op.add_column("model_tokens", sa.Column("actor_user_id", sa.String(), _user_fk("SET NULL")))
    op.create_index(
        "ix_model_tokens_agent_id_actor_user_id", "model_tokens", ["agent_id", "actor_user_id"]
    )
    op.add_column("approvals", sa.Column("requested_by", sa.String(), _user_fk("SET NULL")))
    op.create_table(
        "project_share_settings",
        sa.Column(
            "project_id",
            sa.String(),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("helper_allowance_usd", sa.Numeric(12, 6), nullable=True),
    )


def downgrade() -> None:
    op.drop_table("project_share_settings")
    op.drop_column("approvals", "requested_by")
    op.drop_index("ix_model_tokens_agent_id_actor_user_id", table_name="model_tokens")
    op.drop_column("model_tokens", "actor_user_id")
    op.drop_column("assistant_jobs", "actor_user_id")
    # Helper threads would collide with the owner's chat index: drop them first.
    op.execute("DELETE FROM assistant_threads WHERE helper_user_id IS NOT NULL")
    op.drop_index("uq_assistant_threads_helper_chat", table_name="assistant_threads")
    op.drop_index("uq_assistant_threads_employee_chat", table_name="assistant_threads")
    op.create_index(
        "uq_assistant_threads_employee_chat",
        "assistant_threads",
        ["agent_id"],
        unique=True,
        postgresql_where=sa.text(
            "agent_id IS NOT NULL AND routine_id IS NULL AND NOT outside AND archived_at IS NULL"
        ),
    )
    op.drop_column("assistant_threads", "helper_user_id")
