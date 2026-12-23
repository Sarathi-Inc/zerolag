"""Skill, SkillVersion, SkillPref."""

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from zerolag.db import Base
from zerolag.ids import new_id


def _now() -> datetime:
    return datetime.now(UTC)


class Skill(Base):
    """One skill. `owner_id` null: one of Zerolag's starter skills, visible to everyone."""

    __tablename__ = "skills"
    __table_args__ = (
        CheckConstraint("source IN ('zerolag','imported','yours')", name="ck_skills_source"),
        UniqueConstraint("owner_id", "name", name="uq_skills_owner_id_name"),
        # NULLs are distinct in a unique constraint, so Zerolag's own names need their own index.
        Index(
            "uq_skills_starter_name",
            "name",
            unique=True,
            postgresql_where=text("owner_id IS NULL"),
        ),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: new_id("skl"))
    owner_id: Mapped[str | None] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True, default=None
    )
    name: Mapped[str] = mapped_column(String)
    description: Mapped[str] = mapped_column(String)
    source: Mapped[str] = mapped_column(String)
    source_url: Mapped[str | None] = mapped_column(String, default=None)
    # Handed over by an organisation admin (`orgs.handover`): who had it, and its name then.
    # A colleague's pin of it by that owner and name still finds it (`library.find`).
    previous_owner_id: Mapped[str | None] = mapped_column(String, index=True, default=None)
    previous_name: Mapped[str | None] = mapped_column(String, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, onupdate=_now
    )


class SkillVersion(Base):
    __tablename__ = "skill_versions"
    __table_args__ = (
        CheckConstraint("author IN ('owner','token','zerolag')", name="ck_skill_versions_author"),
    )

    skill_id: Mapped[str] = mapped_column(
        ForeignKey("skills.id", ondelete="CASCADE"), primary_key=True
    )
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    description: Mapped[str] = mapped_column(String)
    body: Mapped[str] = mapped_column(Text)
    files: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    license: Mapped[str | None] = mapped_column(String, default=None)
    author: Mapped[str] = mapped_column(String)
    token_id: Mapped[str | None] = mapped_column(String, default=None)
    # A colleague with an edit share who saved this version (null: the skill's owner).
    editor_id: Mapped[str | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), default=None
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class SkillPref(Base):
    """What Delegate does with a skill, per owner. No row: Delegate can use it, at the latest
    version the owner or Zerolag wrote."""

    __tablename__ = "skill_prefs"

    owner_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    skill_id: Mapped[str] = mapped_column(
        ForeignKey("skills.id", ondelete="CASCADE"), primary_key=True
    )
    delegate_enabled: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=text("true")
    )
    delegate_version: Mapped[int | None] = mapped_column(Integer, default=None)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
