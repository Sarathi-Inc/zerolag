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
    UniqueConstraint,
    false,
)
from sqlalchemy.orm import Mapped, mapped_column

from zerolag.db import Base
from zerolag.ids import new_id

BUILD_STATUSES = ("building", "ready", "build_failed")


def _now() -> datetime:
    return datetime.now(UTC)


class Build(Base):
    __tablename__ = "builds"
    __table_args__ = (
        CheckConstraint("status IN ('building','ready','build_failed')", name="ck_builds_status"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: new_id("bld"))
    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    owner_id: Mapped[str] = mapped_column(String, index=True)
    prd_version: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String, default="building")
    round: Mapped[int] = mapped_column(Integer, default=0)
    # Plain JSON columns: assign new values, never mutate in place.
    stages: Mapped[list[Any]] = mapped_column(JSON, default=list)
    cases: Mapped[list[Any]] = mapped_column(JSON, default=list)
    # The package checks that failed on the last report, as plain sentences.
    checks: Mapped[list[Any]] = mapped_column(JSON, default=list, server_default="[]")
    error: Mapped[str | None] = mapped_column(String, default=None)
    # An improvement's candidate: never a version, the latest build or the live one.
    candidate: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    # The co-editor who started it: what it starts later (its rebuild check) is on their
    # account. None: the owner's (also when that person's account is gone).
    payer_id: Mapped[str | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), default=None
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)


class BuildFile(Base):
    __tablename__ = "build_files"
    __table_args__ = (UniqueConstraint("build_id", "path", name="uq_build_files_build_path"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    build_id: Mapped[str] = mapped_column(ForeignKey("builds.id", ondelete="CASCADE"), index=True)
    path: Mapped[str] = mapped_column(String)
    content: Mapped[str] = mapped_column(Text)
