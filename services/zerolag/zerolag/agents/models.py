"""Native agents: the data a chat or io agent used to keep in its own SQLite file, now in
Zerolag's Postgres. Every row is scoped by project, environment and session: `deployed`
rows have session `""`; `preview` and `check` rows carry the session of the test run."""

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from zerolag.db import Base
from zerolag.ids import new_id

ENVS = ("deployed", "preview", "check")
_ENV_CHECK = "env IN ('deployed','preview','check')"
# The startup cleanup deletes whole `preview` and `check` environments: an index on them only
# (deployed rows are most rows) keeps those deletes off full-table scans.
TEMP_ENVS = "env <> 'deployed'"


# A task's final statuses (`agents.task.store.TERMINAL`, kept equal by a test): admission and
# recovery scan the unfinished tasks only, by this partial index.
UNFINISHED_TASKS = "status NOT IN ('succeeded','failed','cancelled','stopped','interrupted')"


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


def _json() -> JSON:
    """Task data as the template stored it: a None value is SQL NULL, not JSON `null`."""
    return JSON(none_as_null=True)


def _task_fk() -> Mapped[int]:
    return mapped_column(ForeignKey("native_tasks.seq", ondelete="CASCADE"), index=True)


class NativeTask(Base):
    __tablename__ = "native_tasks"
    __table_args__ = (
        UniqueConstraint("project_id", "env", "session", "id", name="uq_native_tasks_scope_id"),
        # Steps, cancels and restarts find a task by its id alone (ids are made unique).
        UniqueConstraint("id", name="uq_native_tasks_id"),
        UniqueConstraint(
            "project_id", "env", "session", "idempotency_key", name="uq_native_tasks_scope_idem"
        ),
        _temp_envs_index("native_tasks"),
        Index(
            "ix_native_tasks_unfinished",
            "project_id",
            "env",
            "session",
            "seq",
            postgresql_where=text(UNFINISHED_TASKS),
        ),
        CheckConstraint(_ENV_CHECK, name="ck_native_tasks_env"),
    )

    seq: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    env: Mapped[str] = mapped_column(String)
    session: Mapped[str] = mapped_column(String, default="")
    id: Mapped[str] = mapped_column(String(40))
    shape: Mapped[str] = mapped_column(String(16))  # research | batch
    status: Mapped[str] = mapped_column(String(16), index=True, default="queued")
    input: Mapped[Any] = mapped_column(_json(), nullable=True)
    instruction: Mapped[str | None] = mapped_column(Text, default=None)
    limits: Mapped[Any] = mapped_column(_json(), nullable=True)
    tokens_in: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    tokens_out: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0, server_default=text("0"))
    tool_calls: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    running_s: Mapped[float] = mapped_column(Float, default=0.0, server_default=text("0"))
    # the end (epoch seconds) of the running time counted so far
    counted_until: Mapped[float | None] = mapped_column(Float, default=None)
    event_seq: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    result: Mapped[Any] = mapped_column(_json(), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, default=None)
    workflow_id: Mapped[str | None] = mapped_column(String(200), default=None)
    app_version: Mapped[str | None] = mapped_column(String(200), default=None)
    webhook_url: Mapped[str | None] = mapped_column(Text, default=None)
    idempotency_key: Mapped[str | None] = mapped_column(String(255), default=None)
    # prompt text, shape, tool names, limits, output schema: taken at creation
    plan_snapshot: Mapped[Any] = mapped_column(_json(), nullable=True)
    build_id: Mapped[str | None] = mapped_column(String, default=None)
    runtime_version: Mapped[str] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)


class NativeTaskEvent(Base):
    __tablename__ = "native_task_events"
    __table_args__ = (
        UniqueConstraint("task_pk", "seq", name="uq_native_task_events_seq"),
        UniqueConstraint("task_pk", "key", name="uq_native_task_events_key"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    task_pk: Mapped[int] = _task_fk()
    seq: Mapped[int] = mapped_column(Integer)  # per task, from 1, gapless
    type: Mapped[str] = mapped_column(String(16))
    key: Mapped[str | None] = mapped_column(String(200), default=None)  # dedupes replays
    data: Mapped[Any] = mapped_column(_json(), nullable=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class NativeTaskItem(Base):
    __tablename__ = "native_task_items"

    task_pk: Mapped[int] = mapped_column(
        ForeignKey("native_tasks.seq", ondelete="CASCADE"), primary_key=True
    )
    index: Mapped[int] = mapped_column(Integer, primary_key=True)
    input: Mapped[Any] = mapped_column(_json(), nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="queued")
    result: Mapped[Any] = mapped_column(_json(), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, default=None)
    usage: Mapped[Any] = mapped_column(_json(), nullable=True)


class NativeTaskTurn(Base):
    __tablename__ = "native_task_turns"
    __table_args__ = (UniqueConstraint("task_pk", "step_key", name="uq_native_task_turns_step"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    task_pk: Mapped[int] = _task_fk()
    step_key: Mapped[str] = mapped_column(String(200))
    messages: Mapped[Any] = mapped_column(_json(), nullable=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class NativeTaskNote(Base):
    """A note the model wrote, or one to-do item of its plan (`kind`)."""

    __tablename__ = "native_task_notes"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    task_pk: Mapped[int] = _task_fk()
    kind: Mapped[str] = mapped_column(String(8), default="note")  # note | plan
    text: Mapped[str] = mapped_column(Text)
    status: Mapped[str | None] = mapped_column(String(16), default=None)  # plan items
    sources: Mapped[Any] = mapped_column(_json(), nullable=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class NativeWebhookDelivery(Base):
    __tablename__ = "native_webhook_deliveries"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    task_pk: Mapped[int] = _task_fk()
    event: Mapped[str] = mapped_column(String(32))
    webhook_id: Mapped[str] = mapped_column(String(100))
    attempt: Mapped[int] = mapped_column(Integer, default=1)
    status_code: Mapped[int | None] = mapped_column(Integer, default=None)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    next_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)


class AgentMoveRun(Base):
    """One admin action that moves agents inside Zerolag (`kind` "move") or tidies what the
    move left behind ("tidy"). `project_id` is set when one agent was asked for; the run
    outlives that project."""

    __tablename__ = "agent_move_runs"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: new_id("amr"))
    kind: Mapped[str] = mapped_column(String(8))  # move | tidy
    started_by: Mapped[str | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), default=None
    )
    project_id: Mapped[str | None] = mapped_column(
        ForeignKey("projects.id", ondelete="SET NULL"), default=None
    )
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    status: Mapped[str] = mapped_column(String(16), default="running")  # running|done|interrupted
    counts: Mapped[Any] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))


class AgentMove(Base):
    """What one run did for one agent."""

    __tablename__ = "agent_moves"
    __table_args__ = (
        Index("ix_agent_moves_run_started", "run_id", "started_at"),
        Index("ix_agent_moves_project_finished", "project_id", "finished_at"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: new_id("amv"))
    run_id: Mapped[str] = mapped_column(ForeignKey("agent_move_runs.id", ondelete="CASCADE"))
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    group: Mapped[str] = mapped_column(String(16))  # container | copy_owed | volume | tidy
    # moved | skipped | failed | tidied | nothing
    outcome: Mapped[str] = mapped_column(String(16))
    reason: Mapped[str | None] = mapped_column(Text, default=None)  # a plain sentence
    # CopyReport fields (runs, conversations, memories, feedback, tasks, interrupted); for a
    # tidy: volumes, images
    counts: Mapped[Any] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
