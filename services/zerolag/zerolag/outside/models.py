"""Outside access: keys, tasks, task events and webhook deliveries.

Software outside Zerolag gives an AI employee tasks over REST with a key. A task's input and
result are stored sealed (Fernet): they hold the caller's data.
"""

from datetime import UTC, datetime
from typing import Literal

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
)
from sqlalchemy.orm import Mapped, mapped_column

from zerolag.db import Base
from zerolag.ids import new_id

TaskStatus = Literal[
    "queued", "running", "waiting", "succeeded", "failed", "cancelled", "stopped", "expired"
]
TaskEventKind = Literal["status", "tool_call", "cost"]
WebhookEvent = Literal["waiting", "ended"]


def _now() -> datetime:
    return datetime.now(UTC)


class EmployeeKey(Base):
    __tablename__ = "employee_keys"
    __table_args__ = (Index("ix_employee_keys_employee_id", "employee_id"),)

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: new_id("ekey"))
    employee_id: Mapped[str] = mapped_column(ForeignKey("employees.id", ondelete="CASCADE"))
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(60))
    key_hash: Mapped[str] = mapped_column(String, unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)


class EmployeeTask(Base):
    __tablename__ = "employee_tasks"
    __table_args__ = (
        CheckConstraint(
            "status IN ('queued','running','waiting','succeeded','failed','cancelled',"
            "'stopped','expired')",
            name="ck_employee_tasks_status",
        ),
        UniqueConstraint("key_id", "idempotency_key", name="uq_employee_tasks_key_id_idem"),
        Index(
            "ix_employee_tasks_employee_id_status_created_at", "employee_id", "status", "created_at"
        ),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: new_id("etk"))
    employee_id: Mapped[str] = mapped_column(ForeignKey("employees.id", ondelete="CASCADE"))
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    key_id: Mapped[str] = mapped_column(ForeignKey("employee_keys.id", ondelete="CASCADE"))
    thread_id: Mapped[str | None] = mapped_column(
        ForeignKey("assistant_threads.id", ondelete="SET NULL"), default=None
    )
    job_id: Mapped[str | None] = mapped_column(
        ForeignKey("assistant_jobs.id", ondelete="SET NULL"), default=None
    )
    status: Mapped[TaskStatus] = mapped_column(String, default="queued")
    input_json: Mapped[str] = mapped_column(Text)  # Fernet ciphertext of {input, data}
    limits_json: Mapped[dict] = mapped_column(JSON, default=dict)
    idempotency_key: Mapped[str | None] = mapped_column(String, default=None)
    webhook_url: Mapped[str | None] = mapped_column(String, default=None)
    result_json: Mapped[str | None] = mapped_column(Text, default=None)  # Fernet ciphertext
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    notified_waiting: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)


class EmployeeTaskEvent(Base):
    __tablename__ = "employee_task_events"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('status','tool_call','cost')", name="ck_employee_task_events_kind"
        ),
    )

    task_id: Mapped[str] = mapped_column(
        ForeignKey("employee_tasks.id", ondelete="CASCADE"), primary_key=True
    )
    seq: Mapped[int] = mapped_column(Integer, primary_key=True)  # unique with task_id
    kind: Mapped[TaskEventKind] = mapped_column(String)
    body_json: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class WebhookDelivery(Base):
    __tablename__ = "webhook_deliveries"
    __table_args__ = (
        CheckConstraint("event IN ('waiting','ended')", name="ck_webhook_deliveries_event"),
        Index("ix_webhook_deliveries_task_id", "task_id"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: new_id("whd"))
    task_id: Mapped[str] = mapped_column(ForeignKey("employee_tasks.id", ondelete="CASCADE"))
    event: Mapped[WebhookEvent] = mapped_column(String)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=_now)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    gave_up_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
