"""Outside access: keys, personal tokens, tasks, task events and webhook deliveries.

Software outside Zerolag gives an AI employee tasks over REST with a key; the owner's own AI
tools reach their employees (and Delegate) with a personal token. A task's input, result and
question are stored sealed (Fernet): they hold the caller's data.
"""

from datetime import UTC, datetime
from decimal import Decimal
from typing import Literal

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
    UniqueConstraint,
    false,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column

from zerolag.db import Base
from zerolag.ids import new_id

TaskStatus = Literal[
    "queued", "running", "waiting", "succeeded", "failed", "cancelled", "stopped", "expired"
]
TaskEventKind = Literal["status", "tool_call", "cost"]
WebhookEvent = Literal["waiting", "ended"]
TokenEventOutcome = Literal["done", "refused", "requested", "failed"]

# How an outside task's key or token is named on approval cards, Work runs and Delegate history.
FROM_OUTSIDE = "From outside · "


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


class PersonalToken(Base):
    """The owner's own token (`zlp_…`) for Zerolag's MCP server: shown once, stored hashed,
    always expiring. It holds `permissions` over the owner's own agents (all, or the chosen
    `project_ids`), and may spend up to `daily_cap_usd` a day. A use token (`use`, one agent)
    made for a backend names the token that asked for it (`requested_by_id`)."""

    __tablename__ = "personal_tokens"
    __table_args__ = (Index("ix_personal_tokens_owner_id", "owner_id"),)

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: new_id("ptk"))
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(60))
    token_hash: Mapped[str] = mapped_column(String, unique=True)
    permissions: Mapped[list[str]] = mapped_column(JSON, default=list)
    all_agents: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    project_ids: Mapped[list[str]] = mapped_column(JSON, default=list)  # Project.id values
    daily_cap_usd: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    confirm_risky: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    # a use token: the token that asked for it (revoking that one leaves this one live)
    requested_by_id: Mapped[str | None] = mapped_column(
        ForeignKey("personal_tokens.id", ondelete="SET NULL"), default=None
    )


class TokenEvent(Base):
    """One call a personal token made: which call, on which agent, how it ended. Never its
    arguments or result; `detail` only names who decided an approval answered in the token's
    app ("Approved by asha@firm.com"). Kept 90 days (`outside/audit.py`)."""

    __tablename__ = "token_events"
    __table_args__ = (
        CheckConstraint(
            "outcome IN ('done','refused','requested','failed')", name="ck_token_events_outcome"
        ),
        Index("ix_token_events_token_id_created_at", "token_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: new_id("tev"))
    token_id: Mapped[str] = mapped_column(ForeignKey("personal_tokens.id", ondelete="CASCADE"))
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    call: Mapped[str] = mapped_column(String(60))
    project_id: Mapped[str | None] = mapped_column(String, default=None)
    outcome: Mapped[TokenEventOutcome] = mapped_column(String)
    status: Mapped[int] = mapped_column(Integer)
    detail: Mapped[str | None] = mapped_column(String(200), default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class EmployeeTask(Base):
    """A task from outside: started by an employee key (`key_id`, always with its employee)
    or by a personal token (`token_id`; no `employee_id` means a Delegate task)."""

    __tablename__ = "employee_tasks"
    __table_args__ = (
        CheckConstraint(
            "status IN ('queued','running','waiting','succeeded','failed','cancelled',"
            "'stopped','expired')",
            name="ck_employee_tasks_status",
        ),
        CheckConstraint(
            "(key_id IS NULL) <> (token_id IS NULL)", name="ck_employee_tasks_one_caller"
        ),
        CheckConstraint(
            "employee_id IS NOT NULL OR token_id IS NOT NULL", name="ck_employee_tasks_employee"
        ),
        UniqueConstraint("key_id", "idempotency_key", name="uq_employee_tasks_key_id_idem"),
        UniqueConstraint("token_id", "idempotency_key", name="uq_employee_tasks_token_id_idem"),
        Index(
            "ix_employee_tasks_employee_id_status_created_at", "employee_id", "status", "created_at"
        ),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: new_id("etk"))
    employee_id: Mapped[str | None] = mapped_column(
        ForeignKey("employees.id", ondelete="CASCADE"), default=None
    )
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    key_id: Mapped[str | None] = mapped_column(
        ForeignKey("employee_keys.id", ondelete="CASCADE"), default=None
    )
    token_id: Mapped[str | None] = mapped_column(
        ForeignKey("personal_tokens.id", ondelete="CASCADE"), default=None
    )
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
    question_json: Mapped[str | None] = mapped_column(Text, default=None)  # Fernet ciphertext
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


TokenRequestStatus = Literal[
    "pending", "approving", "approved", "declined", "expired", "stale", "failed"
]


class TokenRequest(Base):
    """A personal token's call that would change what is live, waiting for the signed-in owner
    to answer it in Zerolag (`public_api/requests.py`). `pin_json` names what it acts on
    (`{"plan": n}`, `{"version": n}` or `{"improvement": id}`); `payload_json` holds the call's
    other, non-secret arguments. Pending ones expire after 7 days."""

    __tablename__ = "token_requests"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending','approving','approved','declined','expired','stale','failed')",
            name="ck_token_requests_status",
        ),
        Index("ix_token_requests_owner_id_status_created_at", "owner_id", "status", "created_at"),
        Index("ix_token_requests_token_id_created_at", "token_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: new_id("trq"))
    token_id: Mapped[str | None] = mapped_column(
        ForeignKey("personal_tokens.id", ondelete="SET NULL"), default=None
    )
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    call: Mapped[str] = mapped_column(String(60))
    summary: Mapped[str] = mapped_column(String(200))
    pin_json: Mapped[dict] = mapped_column(JSON, default=dict)
    payload_json: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[TokenRequestStatus] = mapped_column(String, default="pending")
    result_json: Mapped[dict | None] = mapped_column(JSON, default=None)
    error: Mapped[str | None] = mapped_column(String, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
