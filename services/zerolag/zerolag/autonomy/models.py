"""An agent's autonomy settings: the owner's mode, the standing it has earned, its test pools.
Level 8 plan 2: which version was live when (`DeployEvent`), one row per collected run
(`AgentRun`), the watch on each release (`ReleaseWatch`) and the owner's notices (`Notice`)."""

from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    false,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from zerolag.db import Base
from zerolag.ids import new_id

# Earned: standing rises with clean releases; Suggest: locked at Suggest; Off: no self-improving.
AUTONOMY_MODES = ("earned", "suggest", "off")
STANDINGS = ("suggest", "automatic")
POOLS_STATUSES = ("none", "generating", "ready", "failed")
# "token": a personal token deployed it; "editor": a co-editor put it live
ACTORS = ("owner", "agent", "token", "editor")
WATCH_KINDS = ("rules", "owner")  # a rules-only release, or an owner's rebuild or revert
WATCH_STAGES = ("shadow", "canary", "watching", "closed")
WATCH_OUTCOMES = (
    "clean",
    "not_enough",
    "rolled_back",
    "shadow_failed",
    "canary_failed",
    "replaced",
    "undone",
    "rollback_failed",
)
NOTICE_KINDS = (
    "rolled_back",
    "rollback_failed",
    "shadow_failed",
    "canary_failed",
    "paused",
    "watch_report",
    "rebuild_warning",
    "released",
    "needs_you",
    "promoted",
    "builder_request",
    "drift",
    "judge_check",
)
EMAIL_STATUSES = ("none", "pending", "sent", "failed")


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
    # A second rollback within 14 days pauses automatic improvements until the owner says so.
    paused_after_rollbacks: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false()
    )
    # The last run collected from the agent: "<iso created_at>|<run id>".
    runs_mark: Mapped[str | None] = mapped_column(String, default=None)
    # Level 8 plan 3: automatic improvements started on `auto_day` (UTC), the last weekly
    # re-run and the last clean-up proposal.
    auto_day: Mapped[date | None] = mapped_column(Date, default=None)
    auto_started: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    weekly_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    tidy_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, onupdate=_now
    )


class DeployEvent(Base):
    """A version went live (deployed, or for an AI employee, made the one its jobs use)."""

    __tablename__ = "deploy_events"
    __table_args__ = (
        CheckConstraint(_in("actor", ACTORS), name="ck_deploy_events_actor"),
        Index("ix_deploy_events_project_at", "project_id", "at"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: new_id("dev"))
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    owner_id: Mapped[str] = mapped_column(String)
    version_number: Mapped[int] = mapped_column(Integer)
    build_id: Mapped[str | None] = mapped_column(String, default=None)
    actor: Mapped[str] = mapped_column(String, default="owner")
    # The agent's own rollback (never watched); an automatic release is actor `agent` too.
    rollback: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class AgentRun(Base):
    """One run of a deployed agent or job of an AI employee, with the version that served it.
    Rows older than 35 days are deleted by the watcher."""

    __tablename__ = "agent_runs"
    __table_args__ = (Index("ix_agent_runs_project_created", "project_id", "created_at"),)

    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True
    )
    run_id: Mapped[str] = mapped_column(String, primary_key=True)
    version_number: Mapped[int | None] = mapped_column(Integer, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    failed: Mapped[bool] = mapped_column(Boolean, default=False)
    tool_errors: Mapped[int] = mapped_column(Integer, default=0)
    refused: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd: Mapped[float | None] = mapped_column(Float, default=None)
    seconds: Mapped[float | None] = mapped_column(Float, default=None)


class ReleaseWatch(Base):
    """The watch on one release: shadow, canary (AI employees), then watching real runs until
    the window closes. One open watch per agent."""

    __tablename__ = "release_watch"
    __table_args__ = (
        CheckConstraint(_in("kind", WATCH_KINDS), name="ck_release_watch_kind"),
        CheckConstraint(_in("stage", WATCH_STAGES), name="ck_release_watch_stage"),
        CheckConstraint(
            f"outcome IS NULL OR {_in('outcome', WATCH_OUTCOMES)}",
            name="ck_release_watch_outcome",
        ),
        Index(
            "uq_release_watch_open",
            "project_id",
            unique=True,
            postgresql_where=text("stage <> 'closed'"),
        ),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: new_id("rwt"))
    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    owner_id: Mapped[str] = mapped_column(String, index=True)
    version_number: Mapped[int] = mapped_column(Integer)
    previous_number: Mapped[int | None] = mapped_column(Integer, default=None)
    kind: Mapped[str] = mapped_column(String)
    stage: Mapped[str] = mapped_column(String)
    outcome: Mapped[str | None] = mapped_column(String, default=None)
    improvement_id: Mapped[str | None] = mapped_column(String, default=None)
    gate_passed: Mapped[bool | None] = mapped_column(Boolean, default=None)
    # shadow and canary job ids and their results
    state: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)


class Notice(Base):
    """Something the owner should hear about, shown in Zerolag and (optionally) emailed. The
    body is plain text made by Zerolag: never run, feedback or case text."""

    __tablename__ = "notices"
    __table_args__ = (
        CheckConstraint(_in("kind", NOTICE_KINDS), name="ck_notices_kind"),
        CheckConstraint(_in("email_status", EMAIL_STATUSES), name="ck_notices_email_status"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: new_id("ntc"))
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    project_id: Mapped[str | None] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), default=None
    )
    kind: Mapped[str] = mapped_column(String)
    title: Mapped[str] = mapped_column(String)
    body: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    email_status: Mapped[str] = mapped_column(String, default="none")
    email_attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_email_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
