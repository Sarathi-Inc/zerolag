"""The Assistant's tables: threads, their chat messages, jobs and each job's steps.

Message bodies, a job's first messages and every step's model reply or tool input/result
are stored encrypted (Fernet, ZEROLAG_SECRET_KEY): they hold the person's emails, pages and
app data.
"""

from datetime import UTC, datetime
from decimal import Decimal
from typing import Literal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ColumnElement,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    exists,
    false,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from zerolag.db import Base
from zerolag.ids import new_id

MessageRole = Literal["user", "assistant"]
MessageKind = Literal[
    "text",
    "plan",
    "progress",
    "approval",
    "browser",
    "employee",
    "memory",
    "question",
    "result",
    "error",
]
MESSAGE_KINDS = (
    "text",
    "plan",
    "progress",
    "approval",
    "browser",
    "employee",
    "memory",
    "question",
    "result",
    "error",
)
JobStatus = Literal["running", "waiting", "done", "error", "stopped"]
ACTIVE = ("running", "waiting")
StepKind = Literal["model", "tool"]
# pending: written by the model turn, not started; started: the tool may have run (a crash
# here never re-runs a tool that isn't repeatable); done; unknown: interrupted mid-way by a
# restart, so its outcome is unknown.
StepStatus = Literal["pending", "started", "done", "unknown"]


def _now() -> datetime:
    return datetime.now(UTC)


class AssistantThread(Base):
    __tablename__ = "assistant_threads"
    __table_args__ = (
        Index("ix_assistant_threads_owner_id_updated_at", "owner_id", "updated_at"),
        # An AI employee has one chat thread per person using it (its owner, or someone it
        # is shared with for use), and one thread per routine.
        Index(
            "uq_assistant_threads_employee_chat",
            "agent_id",
            "owner_id",
            unique=True,
            postgresql_where=text(
                "agent_id IS NOT NULL AND routine_id IS NULL AND NOT outside "
                "AND helper_user_id IS NULL AND archived_at IS NULL AND NOT handoff"
            ),
        ),
        # A collaborator's own conversation with an AI employee: one live thread each.
        Index(
            "uq_assistant_threads_helper_chat",
            "agent_id",
            "helper_user_id",
            unique=True,
            postgresql_where=text("helper_user_id IS NOT NULL AND archived_at IS NULL"),
        ),
        # One thread per routine for each person running it (its owner, or someone it is
        # shared with who turned it on).
        Index(
            "uq_assistant_threads_routine_id",
            "routine_id",
            "owner_id",
            unique=True,
            postgresql_where=text("routine_id IS NOT NULL"),
        ),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: new_id("ath"))
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    title: Mapped[str] = mapped_column(String, default="")
    # None: the Assistant's. Otherwise an AI employee's (its project id).
    agent_id: Mapped[str | None] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), default=None
    )
    # The routine whose runs this thread holds (None: a chat). No foreign key: a routine
    # dropped from the plan leaves its thread, and its history, behind.
    routine_id: Mapped[str | None] = mapped_column(String, default=None)
    # A tool read data from outside the conversation (mail, pages, app data): memory saves
    # from here on wait for the person's approval.
    read_outside_data: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    # A thread an outside caller's task runs on (one per task): not the employee's chat.
    outside: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    # A thread a hand-off runs on (one per hand-off): not the employee's chat.
    handoff: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    # A private thread has no memory block, no memory tools and no saves.
    private: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    # A collaborator's helper thread (owned by the owner's account): the collaborator.
    helper_user_id: Mapped[str | None] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), default=None
    )
    # Set when the person starts a new conversation: kept for search, no longer shown.
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, onupdate=_now
    )


class AssistantMessage(Base):
    __tablename__ = "assistant_messages"
    __table_args__ = (
        CheckConstraint("role IN ('user','assistant')", name="ck_assistant_messages_role"),
        CheckConstraint(
            "kind IN ('text','plan','progress','approval','browser','employee','memory',"
            "'question','result','error')",
            name="ck_assistant_messages_kind",
        ),
        Index("ix_assistant_messages_thread_id_created_at", "thread_id", "created_at"),
        Index("ix_assistant_messages_memory_id", "memory_id"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: new_id("asm"))
    thread_id: Mapped[str] = mapped_column(ForeignKey("assistant_threads.id", ondelete="CASCADE"))
    # The job that posted it (None: the person's own message).
    job_id: Mapped[str | None] = mapped_column(String, default=None)
    role: Mapped[MessageRole] = mapped_column(String)
    kind: Mapped[MessageKind] = mapped_column(String)
    body_json: Mapped[str] = mapped_column(Text)  # Fernet ciphertext of the JSON body
    # A `memory` message's memory (plain, so erasing a memory can find its messages unsealed).
    memory_id: Mapped[str | None] = mapped_column(String, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class AssistantJob(Base):
    __tablename__ = "assistant_jobs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('running','waiting','done','error','stopped')",
            name="ck_assistant_jobs_status",
        ),
        Index("ix_assistant_jobs_owner_id_status", "owner_id", "status"),
        Index("ix_assistant_jobs_thread_id", "thread_id"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: new_id("asj"))
    thread_id: Mapped[str] = mapped_column(ForeignKey("assistant_threads.id", ondelete="CASCADE"))
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    # The agent identity the job runs as (the Assistant's built-in agent row).
    agent_id: Mapped[str] = mapped_column(String)
    # Which registered spec builds its prompt and tools ("assistant"; plan 5 adds its own).
    kind: Mapped[str] = mapped_column(String)
    model: Mapped[str] = mapped_column(String)
    status: Mapped[JobStatus] = mapped_column(String, default="running")
    steps: Mapped[int] = mapped_column(Integer, default=0)  # tool calls made
    spent_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6), default=Decimal(0))
    active_seconds: Mapped[float] = mapped_column(Float, default=0.0)  # waits excluded
    max_steps: Mapped[int] = mapped_column(Integer)
    max_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6))
    max_seconds: Mapped[int] = mapped_column(Integer)
    error: Mapped[str | None] = mapped_column(String, default=None)
    stop_requested: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    # Set once a tool result from outside the conversation has been read in this job.
    read_outside_data: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    # Started for an outside caller's task (copied from its thread in `start_job`).
    outside: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    # The collaborator who started the job (None: the owner or no one).
    actor_user_id: Mapped[str | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), default=None
    )
    # The personal token whose task this job serves (None: not an outside token's work).
    personal_token_id: Mapped[str | None] = mapped_column(
        ForeignKey("personal_tokens.id", ondelete="SET NULL"), default=None
    )
    # The job's current in-process model token (never shown; revoked when the job ends).
    token_id: Mapped[str | None] = mapped_column(String, default=None)
    input_json: Mapped[str] = mapped_column(Text)  # Fernet ciphertext: the first messages
    # An AI employee's job: the version whose learned rules it loaded (Level 8).
    version_number: Mapped[int | None] = mapped_column(Integer, default=None)
    # The hand-off this job serves (None: a job of its own).
    handoff_id: Mapped[str | None] = mapped_column(
        ForeignKey(
            "handoffs.id", ondelete="SET NULL", use_alter=True, name="fk_assistant_jobs_handoff"
        ),
        default=None,
        index=True,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)


class AssistantStep(Base):
    """One model turn or one tool call of a job, at most once per (job, seq). Big outputs
    live here, so the DBOS steps only pass ids and counts."""

    __tablename__ = "assistant_steps"
    __table_args__ = (
        CheckConstraint("kind IN ('model','tool')", name="ck_assistant_steps_kind"),
        CheckConstraint(
            "status IN ('pending','started','done','unknown')", name="ck_assistant_steps_status"
        ),
        UniqueConstraint("job_id", "seq", name="uq_assistant_steps_job_id_seq"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: new_id("asp"))
    job_id: Mapped[str] = mapped_column(ForeignKey("assistant_jobs.id", ondelete="CASCADE"))
    seq: Mapped[int] = mapped_column(Integer)
    kind: Mapped[StepKind] = mapped_column(String)
    name: Mapped[str] = mapped_column(String, default="")  # the tool's name
    tool_use_id: Mapped[str | None] = mapped_column(String, default=None)
    status: Mapped[StepStatus] = mapped_column(String, default="pending")
    body_json: Mapped[str | None] = mapped_column(Text, default=None)  # Fernet ciphertext
    cost_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6), default=Decimal(0))
    seconds: Mapped[float] = mapped_column(Float, default=0.0)
    # What the step left behind for a stop to cancel.
    approval_id: Mapped[str | None] = mapped_column(String, default=None)
    browser_run_id: Mapped[str | None] = mapped_column(String, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)


def message_text(kind: str, body: dict) -> str:
    """The readable text of a message body (a plan as a numbered list), or "" when it has none."""
    if kind == "plan":
        steps = [str(x).strip() for x in body.get("steps") or [] if str(x).strip()]
        return ("Plan:\n" + "\n".join(f"{i}. {x}" for i, x in enumerate(steps, 1))) if steps else ""
    return str(body.get("text") or body.get("summary") or body.get("body") or "").strip()


def on_helper_thread() -> ColumnElement[bool]:
    """An `AssistantJob` filter: the job ran on a collaborator's helper thread (their test of
    an AI employee). Owner views, job slots and Level 8 evidence leave these jobs out."""
    return exists().where(
        AssistantThread.id == AssistantJob.thread_id, AssistantThread.helper_user_id.is_not(None)
    )
