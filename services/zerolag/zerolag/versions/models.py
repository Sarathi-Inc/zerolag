"""Versions: every ready build (or an AI employee's plan + learned rules) is a numbered
version; the Changes list; saved test cases."""

from datetime import UTC, datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from zerolag.db import Base
from zerolag.ids import new_id

VERSION_KINDS = ("plan", "template", "improve")
CHANGE_KINDS = ("version", "revert", "case_added", "case_edited", "case_removed")
# "token" (a source and an actor): the owner's personal token did it, never the owner.
CASE_SOURCES = ("build", "owner", "feedback", "generated", "collaborator", "token", "editor")
# Learn cases teach the improver; Hidden and Core cases only judge its work (Level 8).
CASE_POOLS = ("learn", "hidden", "core")
RUN_STATUSES = ("running", "done", "failed")
ACTORS = ("owner", "agent", "collaborator", "token", "editor")
# The saved-test check of an owner's rebuild (a warning, never a block).
CHECK_STATUSES = ("none", "pending", "running", "done", "failed")


def _now() -> datetime:
    return datetime.now(UTC)


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({','.join(repr(v) for v in values)})"


class AgentVersion(Base):
    __tablename__ = "agent_versions"
    __table_args__ = (
        UniqueConstraint("project_id", "number", name="uq_agent_versions_project_number"),
        CheckConstraint(_in("kind", VERSION_KINDS), name="ck_agent_versions_kind"),
        # A build version has a build (and no rules); an AI employee's version is never built:
        # it is a plan version plus the learned rules.
        CheckConstraint(
            "(build_id IS NOT NULL) OR (rules IS NOT NULL AND prd_version IS NOT NULL)",
            name="ck_agent_versions_build_or_rules",
        ),
        CheckConstraint(_in("check_status", CHECK_STATUSES), name="ck_agent_versions_check"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: new_id("ver"))
    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    owner_id: Mapped[str] = mapped_column(String, index=True)
    number: Mapped[int] = mapped_column(Integer)
    build_id: Mapped[str | None] = mapped_column(
        ForeignKey("builds.id", ondelete="CASCADE"), unique=True, default=None
    )
    # An AI employee's version: the plan version it runs and its learned rules ("" for none).
    prd_version: Mapped[int | None] = mapped_column(Integer, default=None)
    rules: Mapped[str | None] = mapped_column(Text, default=None)
    kind: Mapped[str] = mapped_column(String)
    summary: Mapped[str] = mapped_column(Text)
    # An owner's rebuild checked against the saved tests: the status, the version it was
    # compared with, and the sealed {scorecard, warnings}.
    check_status: Mapped[str] = mapped_column(String, default="none", server_default="none")
    check_base: Mapped[int | None] = mapped_column(Integer, default=None)
    check_ciphertext: Mapped[str | None] = mapped_column(Text, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class AgentChange(Base):
    __tablename__ = "agent_changes"
    __table_args__ = (
        CheckConstraint(_in("kind", CHANGE_KINDS), name="ck_agent_changes_kind"),
        CheckConstraint(_in("actor", ACTORS), name="ck_agent_changes_actor"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: new_id("chg"))
    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    owner_id: Mapped[str] = mapped_column(String, index=True)
    kind: Mapped[str] = mapped_column(String)
    version_number: Mapped[int | None] = mapped_column(Integer, default=None)
    summary: Mapped[str] = mapped_column(Text)
    actor: Mapped[str] = mapped_column(String, default="owner", server_default="owner")
    # The person behind an "editor" or "collaborator" line (shown by their email); None for
    # the owner, a personal token and the agent itself.
    actor_id: Mapped[str | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), default=None
    )
    reason: Mapped[str | None] = mapped_column(Text, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class SavedCase(Base):
    __tablename__ = "saved_cases"
    __table_args__ = (
        UniqueConstraint("project_id", "case_hash", name="uq_saved_cases_project_hash"),
        CheckConstraint(_in("source", CASE_SOURCES), name="ck_saved_cases_source"),
        CheckConstraint(_in("pool", CASE_POOLS), name="ck_saved_cases_pool"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: new_id("cas"))
    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    owner_id: Mapped[str] = mapped_column(String, index=True)
    source: Mapped[str] = mapped_column(String)
    pool: Mapped[str] = mapped_column(String, default="learn", server_default="learn")
    case_ciphertext: Mapped[str] = mapped_column(Text)
    case_hash: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, onupdate=_now
    )


class CaseRun(Base):
    __tablename__ = "case_runs"
    __table_args__ = (CheckConstraint(_in("status", RUN_STATUSES), name="ck_case_runs_status"),)

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: new_id("crn"))
    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    owner_id: Mapped[str] = mapped_column(String, index=True)
    version_number: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String)
    results_json: Mapped[str | None] = mapped_column(Text, default=None)
    passed: Mapped[int] = mapped_column(Integer, default=0)
    total: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(Text, default=None)
    runtime_version: Mapped[str | None] = mapped_column(String, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
