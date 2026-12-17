"""A team build: one approval of a lead's team plan, building its new members in order and
activating the lead last."""

from datetime import UTC, datetime
from typing import Any, Literal

from sqlalchemy import JSON, CheckConstraint, DateTime, ForeignKey, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from zerolag.db import Base
from zerolag.ids import new_id

TeamBuildStatus = Literal["building", "ready", "failed"]
# One step per member, in plan order (plain JSON dicts):
# {key, project_id, name, kind, action: "reuse"|"build"|"activate",
#  status: "waiting"|"running"|"done"|"failed", error: str | None}
StepAction = Literal["reuse", "build", "activate"]
StepStatus = Literal["waiting", "running", "done", "failed"]


def _now() -> datetime:
    return datetime.now(UTC)


class TeamBuild(Base):
    __tablename__ = "team_builds"
    __table_args__ = (
        CheckConstraint("status IN ('building','ready','failed')", name="ck_team_builds_status"),
        Index("ix_team_builds_lead_project_id_created_at", "lead_project_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: new_id("tbd"))
    lead_project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    owner_id: Mapped[str] = mapped_column(String)
    prd_version: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String, default="building")
    # Plain JSON column: always assign a new list, never change the loaded one in place.
    steps: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    error: Mapped[str | None] = mapped_column(String, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
