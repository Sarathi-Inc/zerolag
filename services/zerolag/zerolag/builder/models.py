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
        # One Assistant per owner (its built-in agent row, created lazily).
        Index(
            "uq_projects_owner_id_assistant",
            "owner_id",
            unique=True,
            postgresql_where=text("kind = 'assistant'"),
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
