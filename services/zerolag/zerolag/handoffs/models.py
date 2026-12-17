"""Hand-offs: one agent asks another of the owner's, and the Can ask lists that allow it.

A hand-off's input and result are stored sealed (Fernet): they hold the owner's data. Chains
hold agent ids as strings: a project id, or Delegate's identity agent id.
"""

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    false,
)
from sqlalchemy.orm import Mapped, mapped_column

from zerolag.db import Base
from zerolag.ids import new_id

HandoffStatus = Literal["queued", "running", "done", "failed", "stopped"]
CalleeKind = Literal["employee", "agent"]


def _now() -> datetime:
    return datetime.now(UTC)


class Handoff(Base):
    __tablename__ = "handoffs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('queued','running','done','failed','stopped')",
            name="ck_handoffs_status",
        ),
        CheckConstraint("callee_kind IN ('employee','agent')", name="ck_handoffs_callee_kind"),
        CheckConstraint("depth BETWEEN 1 AND 3", name="ck_handoffs_depth"),
        Index("ix_handoffs_root_job_id", "root_job_id"),
        Index("ix_handoffs_owner_id_status", "owner_id", "status"),
        Index("ix_handoffs_job_id", "job_id"),
        Index("ix_handoffs_caller_job_id", "caller_job_id"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: new_id("hof"))
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    # The job the whole chain started from, and the job (and its step) that made this call.
    root_job_id: Mapped[str] = mapped_column(ForeignKey("assistant_jobs.id", ondelete="CASCADE"))
    caller_job_id: Mapped[str] = mapped_column(ForeignKey("assistant_jobs.id", ondelete="CASCADE"))
    caller_seq: Mapped[int] = mapped_column(Integer)
    # A project id, or Delegate's identity agent id.
    caller_agent_id: Mapped[str] = mapped_column(String)
    callee_project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    callee_kind: Mapped[CalleeKind] = mapped_column(String)
    depth: Mapped[int] = mapped_column(Integer)
    # Agent ids from the root to the callee, inclusive.
    chain: Mapped[list[Any]] = mapped_column(JSON, default=list)
    send_back_of: Mapped[str | None] = mapped_column(
        ForeignKey("handoffs.id", ondelete="SET NULL"), default=None
    )
    # The thread the callee works on, and the job that does the work.
    thread_id: Mapped[str | None] = mapped_column(
        ForeignKey("assistant_threads.id", ondelete="SET NULL"), default=None
    )
    job_id: Mapped[str | None] = mapped_column(
        ForeignKey("assistant_jobs.id", ondelete="SET NULL"), default=None
    )
    status: Mapped[HandoffStatus] = mapped_column(String, default="queued")
    input_json: Mapped[str] = mapped_column(Text)  # sealed {request, what_to_fix?}
    result_json: Mapped[str | None] = mapped_column(Text, default=None)  # sealed {text}|{error}
    cost_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6), default=Decimal(0))
    outside: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)


class CanAsk(Base):
    """One agent an AI employee may hand work to (the owner's setting, beside the employee)."""

    __tablename__ = "employee_can_ask"
    __table_args__ = (Index("ix_employee_can_ask_member_project_id", "member_project_id"),)

    employee_project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True
    )
    member_project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True
    )
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    position: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
