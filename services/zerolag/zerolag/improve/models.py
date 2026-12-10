"""An improvement run: the learned rules it proposes, its candidate build and the comparison."""

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import JSON, CheckConstraint, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from zerolag.db import Base
from zerolag.ids import new_id

IMPROVEMENT_STATUSES = ("running", "review", "failed", "approved", "discarded")


def _now() -> datetime:
    return datetime.now(UTC)


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({','.join(repr(v) for v in values)})"


class Improvement(Base):
    __tablename__ = "improvements"
    __table_args__ = (
        CheckConstraint(_in("status", IMPROVEMENT_STATUSES), name="ck_improvements_status"),
        CheckConstraint("attempt BETWEEN 1 AND 3", name="ck_improvements_attempt"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: new_id("imp"))
    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    owner_id: Mapped[str] = mapped_column(String, index=True)
    status: Mapped[str] = mapped_column(String, default="running")
    # Progress as a plain sentence while it runs.
    stage: Mapped[str | None] = mapped_column(String, default=None)
    attempt: Mapped[int] = mapped_column(Integer, default=1)
    base_version_id: Mapped[str] = mapped_column(
        ForeignKey("agent_versions.id", ondelete="CASCADE")
    )
    candidate_build_id: Mapped[str | None] = mapped_column(
        ForeignKey("builds.id", ondelete="SET NULL"), default=None
    )
    old_rules: Mapped[str] = mapped_column(Text, default="")
    new_rules: Mapped[str | None] = mapped_column(Text, default=None)
    sentence: Mapped[str | None] = mapped_column(Text, default=None)
    # sealed per-case comparison of the live version and the candidate
    results_ciphertext: Mapped[str | None] = mapped_column(Text, default=None)
    live_passed: Mapped[int] = mapped_column(Integer, default=0)
    live_total: Mapped[int] = mapped_column(Integer, default=0)
    candidate_passed: Mapped[int] = mapped_column(Integer, default=0)
    candidate_total: Mapped[int] = mapped_column(Integer, default=0)
    regressions: Mapped[int] = mapped_column(Integer, default=0)
    # The feedback items behind it. Plain JSON: assign new values, never mutate in place.
    feedback_ids: Mapped[list[Any]] = mapped_column(JSON, default=list)
    error: Mapped[str | None] = mapped_column(Text, default=None)
    discard_reason: Mapped[str | None] = mapped_column(Text, default=None)
    version_number: Mapped[int | None] = mapped_column(Integer, default=None)  # on approval
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
