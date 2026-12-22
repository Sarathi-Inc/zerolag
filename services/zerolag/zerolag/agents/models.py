"""Native agents: the data a chat or io agent used to keep in its own SQLite file, now in
Zerolag's Postgres. Every row is scoped by project, environment and session: `deployed`
rows have session `""`; `preview` and `check` rows carry the session of the test run."""

from datetime import UTC, datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from zerolag.db import Base

ENVS = ("deployed", "preview", "check")
_ENV_CHECK = "env IN ('deployed','preview','check')"
# The startup cleanup deletes whole `preview` and `check` environments: an index on them only
# (deployed rows are most rows) keeps those deletes off full-table scans.
TEMP_ENVS = "env <> 'deployed'"


def _temp_envs_index(table: str) -> Index:
    return Index(
        f"ix_{table}_temp_envs", "env", "project_id", "session", postgresql_where=text(TEMP_ENVS)
    )


def _now() -> datetime:
    return datetime.now(UTC)


def _project_id() -> Mapped[str]:
    return mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True, index=True
    )


class NativeRun(Base):
    __tablename__ = "native_runs"
    __table_args__ = (
        UniqueConstraint("project_id", "env", "session", "id", name="uq_native_runs_scope_id"),
        Index("ix_native_runs_scope_user", "project_id", "env", "session", "user_id"),
        _temp_envs_index("native_runs"),
        CheckConstraint(_ENV_CHECK, name="ck_native_runs_env"),
        CheckConstraint("status IN ('succeeded','failed')", name="ck_native_runs_status"),
    )

    seq: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    env: Mapped[str] = mapped_column(String)
    session: Mapped[str] = mapped_column(String, default="")
    id: Mapped[str] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    status: Mapped[str] = mapped_column(String)
    input_json: Mapped[str] = mapped_column(Text)
    output: Mapped[str | None] = mapped_column(Text, default=None)
    model: Mapped[str | None] = mapped_column(String, default=None)
    input_tokens: Mapped[int | None] = mapped_column(Integer, default=None)
    output_tokens: Mapped[int | None] = mapped_column(Integer, default=None)
    latency_ms: Mapped[int | None] = mapped_column(Integer, default=None)
    error: Mapped[str | None] = mapped_column(Text, default=None)
    conversation_id: Mapped[str | None] = mapped_column(String, default=None)
    user_id: Mapped[str | None] = mapped_column(String, default=None)
    tool_calls_json: Mapped[str | None] = mapped_column(Text, default=None)
    build_id: Mapped[str | None] = mapped_column(String, default=None)
    runtime_version: Mapped[str] = mapped_column(String)


class NativeConversation(Base):
    __tablename__ = "native_conversations"
    __table_args__ = (
        CheckConstraint(_ENV_CHECK, name="ck_native_conversations_env"),
        _temp_envs_index("native_conversations"),
    )

    project_id: Mapped[str] = _project_id()
    env: Mapped[str] = mapped_column(String, primary_key=True)
    session: Mapped[str] = mapped_column(String, primary_key=True, default="")
    id: Mapped[str] = mapped_column(String, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    user_id: Mapped[str | None] = mapped_column(String, default=None)


class NativeMemory(Base):
    __tablename__ = "native_memories"
    __table_args__ = (
        CheckConstraint(_ENV_CHECK, name="ck_native_memories_env"),
        _temp_envs_index("native_memories"),
    )

    project_id: Mapped[str] = _project_id()
    env: Mapped[str] = mapped_column(String, primary_key=True)
    session: Mapped[str] = mapped_column(String, primary_key=True, default="")
    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    user_id: Mapped[str] = mapped_column(String)
    text: Mapped[str] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(10))  # active | closed
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    replaces_id: Mapped[str | None] = mapped_column(String(16), default=None)


class NativeFeedback(Base):
    __tablename__ = "native_feedback"
    __table_args__ = (
        UniqueConstraint(
            "project_id", "env", "session", "run_id", "user_key", name="uq_native_feedback_run_user"
        ),
        CheckConstraint(_ENV_CHECK, name="ck_native_feedback_env"),
        _temp_envs_index("native_feedback"),
    )

    project_id: Mapped[str] = _project_id()
    env: Mapped[str] = mapped_column(String, primary_key=True)
    session: Mapped[str] = mapped_column(String, primary_key=True, default="")
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    run_id: Mapped[str] = mapped_column(String(40))
    user_id: Mapped[str | None] = mapped_column(String, default=None)
    # user_id or "": unlike a NULL, it takes part in the unique constraint
    user_key: Mapped[str] = mapped_column(String, default="")
    rating: Mapped[str] = mapped_column(String(8))  # up | down
    correction: Mapped[str | None] = mapped_column(Text, default=None)
    status: Mapped[str] = mapped_column(String(24), default="received")
    status_note: Mapped[str | None] = mapped_column(Text, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
