"""Connection, AgentAppPermission and AppCall."""

from datetime import UTC, datetime
from typing import Any, Literal

from sqlalchemy import JSON, CheckConstraint, DateTime, ForeignKey, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from zerolag.db import Base
from zerolag.ids import new_id

ConnectionStatus = Literal["pending", "active", "expired", "error"]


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
    """Audit row for one app_run call. Holds a hash of the arguments, never the arguments."""

    __tablename__ = "app_calls"
    __table_args__ = (
        CheckConstraint("outcome IN ('ok','refused','error')", name="ck_app_calls_outcome"),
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
