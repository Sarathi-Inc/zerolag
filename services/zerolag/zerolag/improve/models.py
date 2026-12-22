"""An improvement run: the learned rules it proposes, its candidate build and the comparison."""

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column

from zerolag.db import Base
from zerolag.ids import new_id

IMPROVEMENT_STATUSES = ("running", "review", "failed", "approved", "discarded")
# What started it: the owner (or a collaborator on a shared agent), or (Level 8) new fixes, the weekly check, drift or a clean-up.
# "token": the owner's personal token (an AI tool) started it.
IMPROVEMENT_TRIGGERS = (
    "owner",
    "fixes",
    "weekly",
    "drift",
    "tidy",
    "collaborator",
    "token",
    "editor",
)
RELEASERS = ("owner", "agent", "editor")  # "editor": a co-editor approved it
# Triggers of an improvement a person started: it waits for the owner, never releases itself.
PEOPLE = ("owner", "collaborator", "token", "editor")


def _now() -> datetime:
    return datetime.now(UTC)


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({','.join(repr(v) for v in values)})"


class Improvement(Base):
    __tablename__ = "improvements"
    __table_args__ = (
        CheckConstraint(_in("status", IMPROVEMENT_STATUSES), name="ck_improvements_status"),
        CheckConstraint("attempt BETWEEN 1 AND 3", name="ck_improvements_attempt"),
        CheckConstraint(_in("trigger", IMPROVEMENT_TRIGGERS), name="ck_improvements_trigger"),
        CheckConstraint(
            f"released_by IS NULL OR {_in('released_by', RELEASERS)}",
            name="ck_improvements_released_by",
        ),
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
    trigger: Mapped[str] = mapped_column(String, default="owner", server_default="owner")
    # The release gate's verdict: None until it has run; `gate_rule` is the first failed rule.
    gate_passed: Mapped[bool | None] = mapped_column(Boolean, default=None)
    gate_rule: Mapped[str | None] = mapped_column(String, default=None)
    scorecard_ciphertext: Mapped[str | None] = mapped_column(Text, default=None)  # sealed
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    # Level 8 plan 3: the improver's own short reason when rules can't fix it (untrusted model
    # text: shown in Zerolag only, never emailed), who released it, and why an agent at
    # Automatic still asked.
    builder_request: Mapped[str | None] = mapped_column(Text, default=None)
    released_by: Mapped[str | None] = mapped_column(String, default=None)
    ask_reason: Mapped[str | None] = mapped_column(Text, default=None)
