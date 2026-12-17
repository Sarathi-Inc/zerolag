"""Connection, AgentAppPermission, AppCall, and the approval tables."""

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
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from zerolag.db import Base
from zerolag.ids import new_id

ConnectionStatus = Literal["pending", "active", "expired", "error"]
ApprovalStatus = Literal["pending", "approved", "partly_approved", "rejected", "expired", "done"]
ItemStatus = Literal["pending", "skipped", "running", "ok", "error"]


def _now() -> datetime:
    return datetime.now(UTC)


class Connection(Base):
    __tablename__ = "connections"
    __table_args__ = (
        CheckConstraint("provider IN ('composio','http','mcp')", name="ck_connections_provider"),
        CheckConstraint(
            "status IN ('pending','active','expired','error')", name="ck_connections_status"
        ),
        Index("ix_connections_owner_id_app", "owner_id", "app"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: new_id("con"))
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    provider: Mapped[str] = mapped_column(String)
    app: Mapped[str] = mapped_column(String)
    label: Mapped[str] = mapped_column(String, default="")
    provider_ref: Mapped[str | None] = mapped_column(String, default=None)
    status: Mapped[ConnectionStatus] = mapped_column(String, default="pending")
    config: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    secret_ciphertext: Mapped[str | None] = mapped_column(String, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, onupdate=_now
    )


class AgentAppPermission(Base):
    """What an agent may do in an app. actions=None means every read action of the app."""

    __tablename__ = "agent_app_permissions"

    agent_id: Mapped[str] = mapped_column(String, primary_key=True)
    app: Mapped[str] = mapped_column(String, primary_key=True)
    actions: Mapped[list[str] | None] = mapped_column(JSON, default=None)


class AppCall(Base):
    """Audit row for one app call. Holds a hash of the arguments, never the arguments.

    outcome: ok, refused, error; pending (waiting for the owner's approval); auto_approved
    (ran under a standing permission)."""

    __tablename__ = "app_calls"
    __table_args__ = (
        CheckConstraint(
            "outcome IN ('ok','refused','error','pending','auto_approved')",
            name="ck_app_calls_outcome",
        ),
        Index("ix_app_calls_owner_id_created_at", "owner_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: new_id("apc"))
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    agent_id: Mapped[str | None] = mapped_column(String, default=None)
    token_id: Mapped[str | None] = mapped_column(String, default=None)
    app: Mapped[str] = mapped_column(String)
    action: Mapped[str] = mapped_column(String)
    risk: Mapped[str] = mapped_column(String)
    outcome: Mapped[str] = mapped_column(String)
    duration_ms: Mapped[int] = mapped_column(Integer)
    args_sha256: Mapped[str] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Approval(Base):
    """A request for the owner to approve one or more app actions. Only the owner decides."""

    __tablename__ = "approvals"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending','approved','partly_approved','rejected','expired','done')",
            name="ck_approvals_status",
        ),
        Index("ix_approvals_owner_id_status", "owner_id", "status"),
        Index("ix_approvals_agent_id_status", "agent_id", "status"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: new_id("apr"))
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    # None for a dev token (no agent); such approvals are grouped together per owner.
    agent_id: Mapped[str | None] = mapped_column(String, default=None)
    token_id: Mapped[str | None] = mapped_column(String, default=None)
    # The hand-off whose job asked (a plain string, like `token_id`).
    handoff_id: Mapped[str | None] = mapped_column(String, default=None)
    # The collaborator whose action this asks about (None: the owner's own).
    requested_by: Mapped[str | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), default=None
    )
    summary: Mapped[str] = mapped_column(String, default="")
    status: Mapped[ApprovalStatus] = mapped_column(String, default="pending")
    # sha256 over the sorted (app, action, args_sha256) set, for duplicate detection.
    dedupe_key: Mapped[str] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    edited: Mapped[bool] = mapped_column(Boolean, default=False)
    # The person's reason for declining (Fernet), offered back as a memory to keep.
    reason_ciphertext: Mapped[str | None] = mapped_column(String, default=None)

    items: Mapped[list["ApprovalItem"]] = relationship(
        order_by="ApprovalItem.position",
        lazy="selectin",
        cascade="all, delete-orphan",
    )


class ApprovalItem(Base):
    """One action in an approval. Arguments and result are stored encrypted (Fernet)."""

    __tablename__ = "approval_items"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending','skipped','running','ok','error')",
            name="ck_approval_items_status",
        ),
        CheckConstraint(
            "risk IN ('read','write','send','delete','pay')", name="ck_approval_items_risk"
        ),
        UniqueConstraint("approval_id", "position", name="uq_approval_items_approval_position"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: new_id("api"))
    approval_id: Mapped[str] = mapped_column(ForeignKey("approvals.id", ondelete="CASCADE"))
    position: Mapped[int] = mapped_column(Integer)
    app: Mapped[str] = mapped_column(String)
    action: Mapped[str] = mapped_column(String)
    risk: Mapped[str] = mapped_column(String)
    label: Mapped[str] = mapped_column(String, default="")
    args_ciphertext: Mapped[str] = mapped_column(Text)
    args_sha256: Mapped[str] = mapped_column(String)
    selected: Mapped[bool] = mapped_column(Boolean, default=True)
    # True when the owner changed this item's arguments before approving.
    edited: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[ItemStatus] = mapped_column(String, default="pending")
    # Encrypted JSON of the (capped) result; never plaintext.
    result_json: Mapped[str | None] = mapped_column(Text, default=None)
    error: Mapped[str | None] = mapped_column(String, default=None)
    # Set when the executor claims the item (status becomes running); the sweep fails items
    # that have been running too long.
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    # A browser step's preview: the JPEG, base64 then Fernet-encrypted. Served to the owner only.
    screenshot_ciphertext: Mapped[str | None] = mapped_column(Text, default=None)


class StandingPermission(Base):
    """The owner's "always allow" for one agent's write or send action in one app."""

    __tablename__ = "standing_permissions"

    owner_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    agent_id: Mapped[str] = mapped_column(String, primary_key=True)
    app: Mapped[str] = mapped_column(String, primary_key=True)
    action: Mapped[str] = mapped_column(String, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
