"""BrowserRun and BrowserProfile. Results and saved profile ids are stored encrypted."""

from datetime import UTC, datetime
from typing import Literal

from sqlalchemy import CheckConstraint, DateTime, Float, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from zerolag.db import Base
from zerolag.ids import new_id

RunStatus = Literal[
    "queued", "running", "waiting_approval", "needs_you", "done", "error", "stopped"
]


def _now() -> datetime:
    return datetime.now(UTC)


class BrowserRun(Base):
    __tablename__ = "browser_runs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('queued','running','waiting_approval','needs_you','done','error','stopped')",
            name="ck_browser_runs_status",
        ),
        Index("ix_browser_runs_owner_id_created_at", "owner_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: new_id("brw"))
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    agent_id: Mapped[str | None] = mapped_column(String, default=None)
    token_id: Mapped[str | None] = mapped_column(String, default=None)
    goal: Mapped[str] = mapped_column(Text)
    start_url: Mapped[str | None] = mapped_column(String, default=None)
    profile_id: Mapped[str | None] = mapped_column(String, default=None)
    status: Mapped[RunStatus] = mapped_column(String, default="queued")
    # Encrypted JSON of the result; never plaintext.
    result_json: Mapped[str | None] = mapped_column(Text, default=None)
    error: Mapped[str | None] = mapped_column(String, default=None)
    steps: Mapped[int] = mapped_column(Integer, default=0)
    minutes: Mapped[float] = mapped_column(Float, default=0.0)
    approval_id: Mapped[str | None] = mapped_column(String, default=None)
    # The provider's session, kept so a restart can close it. Never shown.
    session_id: Mapped[str | None] = mapped_column(String, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)


class BrowserProfile(Base):
    """A saved login (a Browserbase context). The context id is encrypted (Fernet)."""

    __tablename__ = "browser_profiles"
    __table_args__ = (Index("ix_browser_profiles_owner_id", "owner_id"),)

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: new_id("brp"))
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String)
    context_ciphertext: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
