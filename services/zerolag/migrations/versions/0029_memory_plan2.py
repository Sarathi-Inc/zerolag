"""memory plan 2: history index, upkeep, close suggestions, approval reasons, new conversations

Revision ID: 0029
Revises: 0028
"""

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector

revision = "0029"
down_revision = "0028"
branch_labels = None
depends_on = None

OLD_PURPOSES = (
    "purpose IN ('builder','preview','agent','dev','knowledge','browser','assistant','employee')"
)
NEW_PURPOSES = (
    "purpose IN ('builder','preview','agent','dev','knowledge','browser','assistant',"
    "'employee','memory')"
)
OLD_SOURCES = "source_kind IN ('chat','outside','decline','owner')"
NEW_SOURCES = "source_kind IN ('chat','outside','decline','owner','upkeep')"
OLD_EVENTS = (
    "saved",
    "approved",
    "rejected",
    "edited",
    "pinned",
    "closed",
    "reopened",
    "deleted",
    "deleted_all",
    "deleted_thread",
    "expired",
    "memory_off",
    "memory_on",
)
NEW_EVENTS = (*OLD_EVENTS, "merged", "suggested")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({','.join(repr(v) for v in values)})"


def _swap_check(table: str, name: str, expr: str) -> None:
    op.drop_constraint(name, table, type_="check")
    op.create_check_constraint(name, table, expr)


def upgrade() -> None:
    op.create_table(
        "history_entries",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("owner_id", sa.String(), nullable=False),
        sa.Column("thread_id", sa.String(), nullable=False),
        sa.Column("message_id", sa.String(), nullable=False),
        sa.Column("agent_id", sa.String(), nullable=True),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("embedding", Vector(768), nullable=True),
        sa.ForeignKeyConstraint(["owner_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["thread_id"], ["assistant_threads.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["message_id"], ["assistant_messages.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("message_id", name="uq_history_entries_message_id"),
    )
    op.create_index("ix_history_entries_owner_id_at", "history_entries", ["owner_id", "at"])
    op.create_index("ix_history_entries_thread_id", "history_entries", ["thread_id"])
    op.create_index(
        "ix_history_entries_embedding",
        "history_entries",
        ["embedding"],
        postgresql_using="hnsw",
        postgresql_ops={"embedding": "vector_cosine_ops"},
    )

    op.add_column(
        "memories",
        sa.Column("closes", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column("memories", sa.Column("related_id", sa.String(), nullable=True))
    op.create_foreign_key(
        "fk_memories_related_id",
        "memories",
        "memories",
        ["related_id"],
        ["id"],
        ondelete="CASCADE",
    )
    # Deleting a memory cascades to the suggestions that point at it.
    op.create_index(
        "ix_memories_related_id",
        "memories",
        ["related_id"],
        postgresql_where=sa.text("related_id IS NOT NULL"),
    )
    _swap_check("memories", "ck_memories_source_kind", NEW_SOURCES)
    _swap_check("memory_events", "ck_memory_events_event", _in("event", NEW_EVENTS))

    op.add_column("users", sa.Column("memory_upkept_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column(
        "assistant_threads", sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.drop_index("uq_assistant_threads_employee_chat", table_name="assistant_threads")
    op.create_index(
        "uq_assistant_threads_employee_chat",
        "assistant_threads",
        ["agent_id"],
        unique=True,
        postgresql_where=sa.text(
            "agent_id IS NOT NULL AND routine_id IS NULL AND archived_at IS NULL"
        ),
    )
    op.add_column("approvals", sa.Column("reason_ciphertext", sa.String(), nullable=True))
    _swap_check("model_tokens", "ck_model_tokens_purpose", NEW_PURPOSES)


def downgrade() -> None:
    # Their usage rows are metering: keep them, under the generic API purpose.
    op.execute("UPDATE model_tokens SET purpose = 'dev' WHERE purpose = 'memory'")
    _swap_check("model_tokens", "ck_model_tokens_purpose", OLD_PURPOSES)
    op.drop_column("approvals", "reason_ciphertext")
    # Archived chats would collide with the live one under the old index: drop them.
    op.execute(
        "DELETE FROM assistant_threads WHERE archived_at IS NOT NULL "
        "AND agent_id IS NOT NULL AND routine_id IS NULL"
    )
    op.drop_index("uq_assistant_threads_employee_chat", table_name="assistant_threads")
    op.create_index(
        "uq_assistant_threads_employee_chat",
        "assistant_threads",
        ["agent_id"],
        unique=True,
        postgresql_where=sa.text("agent_id IS NOT NULL AND routine_id IS NULL"),
    )
    op.drop_column("assistant_threads", "archived_at")
    op.drop_column("users", "memory_upkept_at")
    op.execute("DELETE FROM memory_events WHERE event IN ('merged','suggested')")
    _swap_check("memory_events", "ck_memory_events_event", _in("event", OLD_EVENTS))
    op.execute("DELETE FROM memories WHERE source_kind = 'upkeep'")
    _swap_check("memories", "ck_memories_source_kind", OLD_SOURCES)
    op.drop_index("ix_memories_related_id", table_name="memories")
    op.drop_constraint("fk_memories_related_id", "memories", type_="foreignkey")
    op.drop_column("memories", "related_id")
    # A suggestion to close a memory means nothing without the column.
    op.execute("DELETE FROM memories WHERE closes")
    op.drop_column("memories", "closes")
    op.drop_index("ix_history_entries_embedding", table_name="history_entries")
    op.drop_index("ix_history_entries_thread_id", table_name="history_entries")
    op.drop_index("ix_history_entries_owner_id_at", table_name="history_entries")
    op.drop_table("history_entries")
