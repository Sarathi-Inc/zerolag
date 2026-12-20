"""AI employees' tables: the employee, its routines (and each sharer's own state of them),
and the people scan's checkpoints.

An employee is a builder project (`projects.kind = 'agent'`) whose plan has the template
"employee". Its agent id everywhere (permissions, tokens, approvals, usage) is the project id.
Its chat and each routine's runs live in `assistant_threads` rows carrying that agent id.
"""

from datetime import UTC, datetime
from typing import Any, Literal

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    false,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column

from zerolag.db import Base
from zerolag.ids import new_id

EmployeeStatus = Literal["active", "paused"]
RoutineKind = Literal["schedule", "new_mail"]


def _now() -> datetime:
    return datetime.now(UTC)


class Employee(Base):
    __tablename__ = "employees"
    __table_args__ = (
        CheckConstraint("status IN ('active','paused')", name="ck_employees_status"),
        Index("ix_employees_owner_id", "owner_id"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: new_id("emp"))
    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), unique=True
    )
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    # The plan version it runs (the latest approved one).
    prd_version: Mapped[int] = mapped_column(Integer)
    status: Mapped[EmployeeStatus] = mapped_column(String, default="active")
    # Outside access: the short name in its REST address, whether it takes outside tasks, and
    # the sealed secret that signs its webhooks.
    slug: Mapped[str | None] = mapped_column(String, unique=True, default=None)
    outside_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    webhook_secret: Mapped[str | None] = mapped_column(Text, default=None)
    # Its one chat thread with the person (created on first activation).
    chat_thread_id: Mapped[str | None] = mapped_column(
        ForeignKey("assistant_threads.id", ondelete="SET NULL"), default=None
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, onupdate=_now
    )


class EmployeeRoutine(Base):
    """One routine of an employee, keyed by the plan's `key`. Its runs are jobs on its own
    thread (`assistant_threads.routine_id`)."""

    __tablename__ = "employee_routines"
    __table_args__ = (
        CheckConstraint("kind IN ('schedule','new_mail')", name="ck_employee_routines_kind"),
        UniqueConstraint("employee_id", "key", name="uq_employee_routines_employee_id_key"),
        Index("ix_employee_routines_next_run_at", "next_run_at"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: new_id("rtn"))
    employee_id: Mapped[str] = mapped_column(ForeignKey("employees.id", ondelete="CASCADE"))
    key: Mapped[str] = mapped_column(String)
    name: Mapped[str] = mapped_column(String)
    kind: Mapped[RoutineKind] = mapped_column(String)
    cron: Mapped[str | None] = mapped_column(String, default=None)
    timezone: Mapped[str] = mapped_column(String, default="UTC")
    instructions: Mapped[str] = mapped_column(Text)
    # The plan's limits for one run (null: the defaults).
    limits_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, default=None)
    # Where a new-mail routine's polling has got to (null: not polled yet).
    cursor_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, default=None)
    # Null: not scheduled yet (the tick computes it).
    next_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    last_job_id: Mapped[str | None] = mapped_column(String, default=None)
    # A plain sentence on how the last run (or skip, or poll) went.
    last_outcome: Mapped[str | None] = mapped_column(String, default=None)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, onupdate=_now
    )


class EmployeeRoutinePerson(Base):
    """A routine of a shared AI employee as one person it is shared with for use runs it:
    their own switch (off until they turn it on), new-mail cursor, schedule and last run, and
    their own routine thread (`assistant_threads.routine_id`, owned by them). The routine's
    definition (name, kind, schedule, instructions, limits) stays on `employee_routines`; the
    owner's own state stays there too."""

    __tablename__ = "employee_routine_people"
    __table_args__ = (Index("ix_employee_routine_people_next_run_at", "next_run_at"),)

    routine_id: Mapped[str] = mapped_column(
        ForeignKey("employee_routines.id", ondelete="CASCADE"), primary_key=True
    )
    owner_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    cursor_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, default=None)
    next_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    last_job_id: Mapped[str | None] = mapped_column(String, default=None)
    last_outcome: Mapped[str | None] = mapped_column(String, default=None)
    thread_id: Mapped[str | None] = mapped_column(
        ForeignKey("assistant_threads.id", ondelete="SET NULL"), default=None
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, onupdate=_now
    )


class EmployeeScanPage(Base):
    """A checkpointed page of a long scan (the people ranking's mail headers), so a run cut
    off mid-scan resumes without fetching again. `data` is sealed (Fernet). Pruned after 7
    days."""

    __tablename__ = "employee_scan_pages"
    __table_args__ = (Index("ix_employee_scan_pages_created_at", "created_at"),)

    agent_id: Mapped[str] = mapped_column(String, primary_key=True)
    query_hash: Mapped[str] = mapped_column(String, primary_key=True)
    page_token: Mapped[str] = mapped_column(String, primary_key=True)  # "" for the first page
    data: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
