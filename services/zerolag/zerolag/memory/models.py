"""Memory tables: the facts, their audit events (never any text) and their uses."""

from datetime import UTC, datetime

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Computed,
    DateTime,
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
    false,
    text,
)
from sqlalchemy.dialects.postgresql import TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column

from zerolag.db import Base
from zerolag.ids import new_id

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
    "merged",
    "suggested",
    "shared",
    "unshared",
)


def _now() -> datetime:
    return datetime.now(UTC)


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({','.join(repr(v) for v in values)})"


class Memory(Base):
    __tablename__ = "memories"
    __table_args__ = (
        CheckConstraint(_in("scope", ("personal", "employee", "team")), name="ck_memories_scope"),
        CheckConstraint(
            _in("kind", ("preference", "person", "fact", "correction")), name="ck_memories_kind"
        ),
        CheckConstraint(_in("basis", ("stated", "inferred")), name="ck_memories_basis"),
        CheckConstraint(
            _in("source_kind", ("chat", "outside", "decline", "owner", "upkeep")),
            name="ck_memories_source_kind",
        ),
        CheckConstraint(
            _in("status", ("active", "waiting", "rejected", "closed")), name="ck_memories_status"
        ),
        Index("ix_memories_owner_id_status", "owner_id", "status"),
        Index("ix_memories_owner_id_text_hash", "owner_id", "text_hash"),
        Index(
            "ix_memories_embedding",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
        Index("ix_memories_tsv", "tsv", postgresql_using="gin"),
        Index(
            "ix_memories_related_id",
            "related_id",
            postgresql_where=text("related_id IS NOT NULL"),
        ),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: new_id("mem"))
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    scope: Mapped[str] = mapped_column(String, default="personal", server_default="personal")
    scope_ref: Mapped[str | None] = mapped_column(String, default=None)
    text: Mapped[str] = mapped_column(String(300))
    kind: Mapped[str] = mapped_column(String)
    # `always`, `agent:<id>` or `task:<id>`.
    applies_to: Mapped[str] = mapped_column(String, default="always", server_default="always")
    basis: Mapped[str] = mapped_column(String)
    sensitive: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    source_kind: Mapped[str] = mapped_column(String)
    source_agent_id: Mapped[str | None] = mapped_column(String, default=None)
    source_thread_id: Mapped[str | None] = mapped_column(String, default=None)
    source_job_id: Mapped[str | None] = mapped_column(String, default=None)
    status: Mapped[str] = mapped_column(String)
    valid_from: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    valid_to: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    # The memory this one corrects (kept as history when that one closes).
    replaces_id: Mapped[str | None] = mapped_column(
        ForeignKey("memories.id", ondelete="SET NULL"), default=None
    )
    # A waiting removal: approving it closes the target; it goes with the target.
    removes_id: Mapped[str | None] = mapped_column(
        ForeignKey("memories.id", ondelete="CASCADE"), default=None
    )
    # Set by the person: agents can't change or remove it.
    locked: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    # With `removes_id`: a close suggestion (approving closes the target instead of deleting it).
    closes: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    # The newer fact a close suggestion conflicts with; the suggestion goes with it.
    related_id: Mapped[str | None] = mapped_column(
        ForeignKey("memories.id", ondelete="CASCADE"), default=None
    )
    text_hash: Mapped[str] = mapped_column(String(64))
    embedding: Mapped[list[float] | None] = mapped_column(Vector(768), default=None)
    tsv: Mapped[str | None] = mapped_column(
        TSVECTOR, Computed("to_tsvector('english', text)", persisted=True)
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, onupdate=_now
    )
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)


class MemoryEvent(Base):
    """An audit row. It never holds the fact's text, only its hash."""

    __tablename__ = "memory_events"
    __table_args__ = (
        CheckConstraint(_in("event", EVENTS), name="ck_memory_events_event"),
        Index("ix_memory_events_owner_id_at", "owner_id", "at"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: new_id("mev"))
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    # No foreign key: the trail outlives a deleted memory.
    memory_id: Mapped[str | None] = mapped_column(String, default=None)
    event: Mapped[str] = mapped_column(String)
    # `owner`, `system` or an agent id.
    actor: Mapped[str] = mapped_column(String)
    job_id: Mapped[str | None] = mapped_column(String, default=None)
    thread_id: Mapped[str | None] = mapped_column(String, default=None)
    text_hash: Mapped[str | None] = mapped_column(String(64), default=None)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class MemoryUse(Base):
    """A memory shown to a job (in its block) or found by its search."""

    __tablename__ = "memory_uses"
    __table_args__ = (
        CheckConstraint(_in("how", ("block", "search")), name="ck_memory_uses_how"),
        Index("ix_memory_uses_memory_id_at", "memory_id", "at"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: new_id("mus"))
    memory_id: Mapped[str] = mapped_column(ForeignKey("memories.id", ondelete="CASCADE"))
    job_id: Mapped[str] = mapped_column(String)
    how: Mapped[str] = mapped_column(String)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class HistoryEntry(Base):
    """A searchable pointer to one chat message. The text stays in the (sealed) message; only
    its embedding lives here. A null embedding: the message had no text, so it isn't re-scanned."""

    __tablename__ = "history_entries"
    __table_args__ = (
        UniqueConstraint("message_id", name="uq_history_entries_message_id"),
        Index("ix_history_entries_owner_id_at", "owner_id", "at"),
        Index("ix_history_entries_thread_id", "thread_id"),
        Index(
            "ix_history_entries_embedding",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: new_id("hst"))
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    thread_id: Mapped[str] = mapped_column(ForeignKey("assistant_threads.id", ondelete="CASCADE"))
    message_id: Mapped[str] = mapped_column(ForeignKey("assistant_messages.id", ondelete="CASCADE"))
    agent_id: Mapped[str | None] = mapped_column(String, default=None)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    embedding: Mapped[list[float] | None] = mapped_column(Vector(768), default=None)
