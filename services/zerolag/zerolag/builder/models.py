from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from zerolag.db import Base
from zerolag.ids import new_id

PROJECT_STATUSES = ("conversing", "prd", "approved", "building", "ready", "build_failed")


def _now() -> datetime:
    return datetime.now(UTC)


class Project(Base):
    __tablename__ = "projects"
    __table_args__ = (
        CheckConstraint(
            "status IN ('conversing','prd','approved','building','ready','build_failed')",
            name="ck_projects_status",
        ),
        CheckConstraint("kind IN ('agent','assistant')", name="ck_projects_kind"),
        CheckConstraint("auto_daily_limit BETWEEN 0 AND 2000", name="ck_projects_auto_daily_limit"),
        # One Assistant per owner (its built-in agent row, created lazily).
        Index(
            "uq_projects_owner_id_assistant",
            "owner_id",
            unique=True,
            postgresql_where=text("kind = 'assistant'"),
        ),
        # A team lead's drafted members: one per key (Level 9).
        Index(
            "uq_projects_team_lead_id_team_key",
            "team_lead_id",
            "team_key",
            unique=True,
            postgresql_where=text("team_lead_id IS NOT NULL AND team_key IS NOT NULL"),
        ),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: new_id("prj"))
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    # agent: built in the builder. assistant: the owner's built-in Assistant identity, hidden
    # from every owner-scoped read (the Agents list, the builder, deploys).
    kind: Mapped[str] = mapped_column(String, default="agent", server_default="agent")
    title: Mapped[str] = mapped_column(String)
    prompt: Mapped[str] = mapped_column(String)
    status: Mapped[str] = mapped_column(String, default="conversing")
    # Plain JSON columns: changes are not tracked in place. Always assign a new list
    # (`p.messages = [*p.messages, msg]`), never append to the loaded one.
    messages: Mapped[list[Any]] = mapped_column(JSON, default=list)
    transcript: Mapped[list[Any]] = mapped_column(JSON, default=list)
    # The pinned (reverted-to) version; null means the latest version is current.
    current_version_id: Mapped[str | None] = mapped_column(
        ForeignKey(
            "agent_versions.id",
            ondelete="SET NULL",
            use_alter=True,
            name="fk_projects_current_version",
        ),
        default=None,
    )
    # A project drafted as a member of a lead AI employee's team (Level 9), under `team_key`
    # (the plan's draftKey). Null for every other project.
    team_lead_id: Mapped[str | None] = mapped_column(
        ForeignKey("projects.id", ondelete="SET NULL"), index=True, default=None
    )
    team_key: Mapped[str | None] = mapped_column(String, default=None)
    # How many app actions may run without asking (under "always allow" rules) in 24 hours.
    auto_daily_limit: Mapped[int] = mapped_column(Integer, default=200, server_default=text("200"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, onupdate=_now
    )

    @classmethod
    def owner_visible(cls) -> Any:
        """What OwnerScope shows of this table: built agents only, never the Assistant."""
        return cls.kind == "agent"


class PrdVersion(Base):
    __tablename__ = "prd_versions"
    __table_args__ = (
        UniqueConstraint("project_id", "version", name="uq_prd_versions_project_version"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: new_id("prd"))
    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    owner_id: Mapped[str] = mapped_column(String, index=True)
    version: Mapped[int] = mapped_column(Integer)
    data: Mapped[dict[str, Any]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    # "collaborator" when a collaborator's builder turn submitted it ("owner" or None: the owner)
    submitted_by: Mapped[str | None] = mapped_column(String, default=None)
    # The co-editor who approved it: the work that follows it (its tests, a team build and
    # its retry) is on their account. None: the owner's (also when that account is gone).
    payer_id: Mapped[str | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), default=None
    )


class BuilderTurn(Base):
    """A builder turn a personal token started, run in the background (the Studio's turns run
    in the request). `input_json` is the message, sealed; `messages_before` and `plan_before`
    mark where the turn began, so its reply, question and plan can be read back."""

    __tablename__ = "builder_turns"
    __table_args__ = (
        CheckConstraint(
            "status IN ('queued','running','done','failed')", name="ck_builder_turns_status"
        ),
        UniqueConstraint("token_id", "idempotency_key", name="uq_builder_turns_token_id_idem"),
        Index("ix_builder_turns_project_id_status", "project_id", "status"),
        Index("ix_builder_turns_token_id_created_at", "token_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: new_id("btn"))
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    owner_id: Mapped[str] = mapped_column(String, index=True)
    token_id: Mapped[str | None] = mapped_column(
        ForeignKey("personal_tokens.id", ondelete="SET NULL"), default=None
    )
    status: Mapped[str] = mapped_column(String, default="queued")
    input_json: Mapped[str] = mapped_column(String)
    idempotency_key: Mapped[str | None] = mapped_column(String, default=None)
    messages_before: Mapped[int] = mapped_column(Integer, default=0)
    plan_before: Mapped[int | None] = mapped_column(Integer, default=None)
    error: Mapped[str | None] = mapped_column(String, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
