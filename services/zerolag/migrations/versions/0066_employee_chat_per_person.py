"""Level 10 plan 2a: an AI employee's chat thread is one per person (owner or a person it is
shared with for use), not one per employee

The downgrade archives every live chat thread of someone other than the agent's owner (they
keep their messages): the restored one-chat-per-employee index would otherwise refuse them.

Revision ID: 0066
Revises: 0065
"""

import sqlalchemy as sa
from alembic import op

revision = "0066"
down_revision = "0065"
branch_labels = None
depends_on = None

_CHAT = (
    "agent_id IS NOT NULL AND routine_id IS NULL AND NOT outside "
    "AND helper_user_id IS NULL AND archived_at IS NULL AND NOT handoff"
)


def _chat_index(columns: list[str]) -> None:
    op.drop_index("uq_assistant_threads_employee_chat", table_name="assistant_threads")
    op.create_index(
        "uq_assistant_threads_employee_chat",
        "assistant_threads",
        columns,
        unique=True,
        postgresql_where=sa.text(_CHAT),
    )


def upgrade() -> None:
    _chat_index(["agent_id", "owner_id"])


def downgrade() -> None:
    op.execute(
        "UPDATE assistant_threads AS t SET archived_at = now() "
        f"WHERE {_CHAT} AND owner_id <> "
        "(SELECT p.owner_id FROM projects AS p WHERE p.id = t.agent_id)"
    )
    _chat_index(["agent_id"])
