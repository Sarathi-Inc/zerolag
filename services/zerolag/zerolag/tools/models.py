"""ToolEvent: one row per tool call through the gateway, refusals included."""

from datetime import UTC, datetime
from decimal import Decimal
from typing import Literal

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Integer, Numeric, String
from sqlalchemy.orm import Mapped, mapped_column

from zerolag.db import Base
from zerolag.ids import new_id

ToolStatus = Literal["ok", "error", "refused", "pending"]


def _now() -> datetime:
    return datetime.now(UTC)


class ToolEvent(Base):
    __tablename__ = "tool_events"
    __table_args__ = (
        CheckConstraint(
            "status IN ('ok','error','refused','pending')", name="ck_tool_events_status"
        ),
        Index("ix_tool_events_owner_id_created_at", "owner_id", "created_at"),
        Index("ix_tool_events_token_id_run_id", "token_id", "run_id"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: new_id("tev"))
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    agent_id: Mapped[str | None] = mapped_column(String, default=None)
    token_id: Mapped[str] = mapped_column(ForeignKey("model_tokens.id", ondelete="CASCADE"))
    tool: Mapped[str] = mapped_column(String)
    provider: Mapped[str | None] = mapped_column(String, default=None)
    run_id: Mapped[str | None] = mapped_column(String, default=None)
    status: Mapped[ToolStatus] = mapped_column(String)
    cost_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6))
    latency_ms: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
