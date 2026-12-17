"""Level 9: a hand-off's thread is not the AI employee's chat (the one-chat index skips it);
hand-offs are found by the job that made them

The downgrade deletes every hand-off thread (and, through their foreign keys, their messages
and jobs): the restored one-chat index would otherwise refuse an employee with both a chat and
a hand-off thread. Hand-off history is lost on a downgrade.

Revision ID: 0049
Revises: 0048
"""

import sqlalchemy as sa
from alembic import op

revision = "0049"
down_revision = "0048"
branch_labels = None
depends_on = None

_CHAT = (
    "agent_id IS NOT NULL AND routine_id IS NULL AND NOT outside "
    "AND helper_user_id IS NULL AND archived_at IS NULL"
)


def _chat_index(where: str) -> None:
    op.drop_index("uq_assistant_threads_employee_chat", table_name="assistant_threads")
    op.create_index(
        "uq_assistant_threads_employee_chat",
        "assistant_threads",
        ["agent_id"],
        unique=True,
        postgresql_where=sa.text(where),
    )


def upgrade() -> None:
    _chat_index(_CHAT + " AND NOT handoff")
    op.create_index("ix_handoffs_caller_job_id", "handoffs", ["caller_job_id"])


def downgrade() -> None:
    op.drop_index("ix_handoffs_caller_job_id", table_name="handoffs")
    op.execute("DELETE FROM assistant_threads WHERE handoff")
    _chat_index(_CHAT)
