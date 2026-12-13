"""An agent's autonomy settings: the owner's mode, the standing it has earned, its test pools."""

from datetime import UTC, datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from zerolag.db import Base

# Earned: standing rises with clean releases; Suggest: locked at Suggest; Off: no self-improving.
AUTONOMY_MODES = ("earned", "suggest", "off")
STANDINGS = ("suggest", "automatic")
POOLS_STATUSES = ("none", "generating", "ready", "failed")


def _now() -> datetime:
    return datetime.now(UTC)


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({','.join(repr(v) for v in values)})"


class AgentAutonomy(Base):
    __tablename__ = "agent_autonomy"
    __table_args__ = (
        CheckConstraint(_in("mode", AUTONOMY_MODES), name="ck_agent_autonomy_mode"),
        CheckConstraint(_in("standing", STANDINGS), name="ck_agent_autonomy_standing"),
        CheckConstraint(_in("pools_status", POOLS_STATUSES), name="ck_agent_autonomy_pools"),
    )

    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True
    )
    owner_id: Mapped[str] = mapped_column(String, index=True)
    mode: Mapped[str] = mapped_column(String, default="earned")
    standing: Mapped[str] = mapped_column(String, default="suggest")
    clean_releases: Mapped[int] = mapped_column(Integer, default=0)
    last_rollback_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    pools_status: Mapped[str] = mapped_column(String, default="none")
    pools_error: Mapped[str | None] = mapped_column(Text, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, onupdate=_now
    )
