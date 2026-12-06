"""memory: memories, memory_events, memory_uses, and the flags they need on users, threads, jobs

Revision ID: 0027
Revises: 0026
"""

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects.postgresql import TSVECTOR

revision = "0027"
down_revision = "0026"
branch_labels = None
depends_on = None

OLD_KINDS = "kind IN ('text','plan','progress','approval','browser','employee','result','error')"
NEW_KINDS = (
    "kind IN ('text','plan','progress','approval','browser','employee','memory','result','error')"
)
EVENTS = (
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


# Tools whose results never count as outside data (a copy of `zerolag.memory.tools.EXEMPT`:
# migrations don't import runtime code).
EXEMPT = (
    "memory_search",
    "remember",
    "forget",
    "share_plan",
    "progress",
    "final_answer",
    "propose_employee",
)


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({','.join(repr(v) for v in values)})"


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    op.add_column(
        "users",
        sa.Column("memory_enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
    )
    op.add_column(
        "users",
        sa.Column("memory_sensitive", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column(
        "assistant_threads",
        sa.Column("read_outside_data", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column(
        "assistant_threads",
        sa.Column("private", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column(
        "assistant_jobs",
        sa.Column("read_outside_data", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.drop_constraint("ck_assistant_messages_kind", "assistant_messages", type_="check")
    op.create_check_constraint("ck_assistant_messages_kind", "assistant_messages", NEW_KINDS)
    # Jobs that already ran a tool read outside data, and their threads carry it as context
    # into follow-up jobs: flag both, so a later save there waits for the person.
    outside = f"s.kind = 'tool' AND NOT {_in('s.name', EXEMPT)}"
    op.execute(
        "UPDATE assistant_jobs j SET read_outside_data = true WHERE EXISTS "
        f"(SELECT 1 FROM assistant_steps s WHERE s.job_id = j.id AND {outside})"
    )
    op.execute(
        "UPDATE assistant_threads t SET read_outside_data = true WHERE EXISTS "
        "(SELECT 1 FROM assistant_jobs j WHERE j.thread_id = t.id AND j.read_outside_data)"
    )

    op.create_table(
        "memories",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("owner_id", sa.String(), nullable=False),
        sa.Column("scope", sa.String(), nullable=False, server_default="personal"),
        sa.Column("scope_ref", sa.String(), nullable=True),
        sa.Column("text", sa.String(length=300), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("applies_to", sa.String(), nullable=False, server_default="always"),
        sa.Column("basis", sa.String(), nullable=False),
        sa.Column("sensitive", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("source_kind", sa.String(), nullable=False),
        sa.Column("source_agent_id", sa.String(), nullable=True),
        sa.Column("source_thread_id", sa.String(), nullable=True),
        sa.Column("source_job_id", sa.String(), nullable=True),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("valid_from", sa.DateTime(timezone=True), nullable=False),
        sa.Column("valid_to", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("replaces_id", sa.String(), nullable=True),
        sa.Column("removes_id", sa.String(), nullable=True),
        sa.Column("locked", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("text_hash", sa.String(length=64), nullable=False),
        sa.Column("embedding", Vector(768), nullable=True),
        sa.Column(
            "tsv",
            TSVECTOR(),
            sa.Computed("to_tsvector('english', text)", persisted=True),
            nullable=True,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            _in("scope", ("personal", "employee", "team")), name="ck_memories_scope"
        ),
        sa.CheckConstraint(
            _in("kind", ("preference", "person", "fact", "correction")), name="ck_memories_kind"
        ),
        sa.CheckConstraint(_in("basis", ("stated", "inferred")), name="ck_memories_basis"),
        sa.CheckConstraint(
            _in("source_kind", ("chat", "outside", "decline", "owner")),
            name="ck_memories_source_kind",
        ),
        sa.CheckConstraint(
            _in("status", ("active", "waiting", "rejected", "closed")), name="ck_memories_status"
        ),
        sa.ForeignKeyConstraint(["owner_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["replaces_id"], ["memories.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["removes_id"], ["memories.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_memories_owner_id_status", "memories", ["owner_id", "status"])
    op.create_index("ix_memories_owner_id_text_hash", "memories", ["owner_id", "text_hash"])
    op.create_index(
        "ix_memories_embedding",
        "memories",
        ["embedding"],
        postgresql_using="hnsw",
        postgresql_ops={"embedding": "vector_cosine_ops"},
    )
    op.create_index("ix_memories_tsv", "memories", ["tsv"], postgresql_using="gin")

    op.create_table(
        "memory_events",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("owner_id", sa.String(), nullable=False),
        sa.Column("memory_id", sa.String(), nullable=True),
        sa.Column("event", sa.String(), nullable=False),
        sa.Column("actor", sa.String(), nullable=False),
        sa.Column("job_id", sa.String(), nullable=True),
        sa.Column("thread_id", sa.String(), nullable=True),
        sa.Column("text_hash", sa.String(length=64), nullable=True),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(_in("event", EVENTS), name="ck_memory_events_event"),
        sa.ForeignKeyConstraint(["owner_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_memory_events_owner_id_at", "memory_events", ["owner_id", "at"])

    op.create_table(
        "memory_uses",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("memory_id", sa.String(), nullable=False),
        sa.Column("job_id", sa.String(), nullable=False),
        sa.Column("how", sa.String(), nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(_in("how", ("block", "search")), name="ck_memory_uses_how"),
        sa.ForeignKeyConstraint(["memory_id"], ["memories.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_memory_uses_memory_id_at", "memory_uses", ["memory_id", "at"])


def downgrade() -> None:
    op.drop_index("ix_memory_uses_memory_id_at", table_name="memory_uses")
    op.drop_table("memory_uses")
    op.drop_index("ix_memory_events_owner_id_at", table_name="memory_events")
    op.drop_table("memory_events")
    op.drop_index("ix_memories_tsv", table_name="memories")
    op.drop_index("ix_memories_embedding", table_name="memories")
    op.drop_index("ix_memories_owner_id_text_hash", table_name="memories")
    op.drop_index("ix_memories_owner_id_status", table_name="memories")
    op.drop_table("memories")
    # Memory notices have no place without the feature.
    op.execute("DELETE FROM assistant_messages WHERE kind = 'memory'")
    op.drop_constraint("ck_assistant_messages_kind", "assistant_messages", type_="check")
    op.create_check_constraint("ck_assistant_messages_kind", "assistant_messages", OLD_KINDS)
    op.drop_column("assistant_jobs", "read_outside_data")
    op.drop_column("assistant_threads", "private")
    op.drop_column("assistant_threads", "read_outside_data")
    op.drop_column("users", "memory_sensitive")
    op.drop_column("users", "memory_enabled")
