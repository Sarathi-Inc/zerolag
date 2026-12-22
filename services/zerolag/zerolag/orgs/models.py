"""Organisation, OrgMember, Department, DepartmentMember, OrgInvite, Share."""

from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from zerolag.db import Base
from zerolag.ids import new_id


def _now() -> datetime:
    return datetime.now(UTC)


class Organisation(Base):
    __tablename__ = "organisations"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: new_id("org"))
    name: Mapped[str] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    # The organisation's totals, set by the platform admin: None = no organisation limit (only
    # each person's own share applies). Counted in the organisation's day (`timezone`, None =
    # UTC).
    daily_cap_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 6), default=None)
    monthly_cap_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 6), default=None)
    timezone: Mapped[str | None] = mapped_column(String, default=None)


class OrgMember(Base):
    """One organisation per person: `user_id` is unique. The role is the organisation role,
    not the Zerolag platform admin flag on the user."""

    __tablename__ = "org_members"
    __table_args__ = (CheckConstraint("role IN ('admin','member')", name="ck_org_members_role"),)

    org_id: Mapped[str] = mapped_column(
        ForeignKey("organisations.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True, unique=True
    )
    role: Mapped[str] = mapped_column(String)
    joined_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Department(Base):
    __tablename__ = "departments"
    __table_args__ = (
        Index("uq_departments_org_lower_name", "org_id", text("lower(name)"), unique=True),
        Index(
            "uq_departments_one_default",
            "org_id",
            unique=True,
            postgresql_where=text("is_default"),
        ),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: new_id("dep"))
    org_id: Mapped[str] = mapped_column(
        ForeignKey("organisations.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class DepartmentMember(Base):
    __tablename__ = "department_members"

    department_id: Mapped[str] = mapped_column(
        ForeignKey("departments.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True, index=True
    )


class OrgInvite(Base):
    __tablename__ = "org_invites"
    __table_args__ = (CheckConstraint("role IN ('admin','member')", name="ck_org_invites_role"),)

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: new_id("oiv"))
    org_id: Mapped[str] = mapped_column(
        ForeignKey("organisations.id", ondelete="CASCADE"), index=True
    )
    email: Mapped[str] = mapped_column(String, index=True)
    role: Mapped[str] = mapped_column(String)
    invited_by: Mapped[str | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), default=None
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)


# Kept in step with migration 0078 and `orgs.access.LEVELS`.
SHARE_KINDS_CHECK = "kind IN ('agent','skill','wiki','memory','connection')"
SHARE_LEVELS_CHECK = (
    "(kind IN ('agent','skill') AND level IN ('use','edit'))"
    " OR (kind IN ('wiki','memory') AND level = 'use')"
    " OR (kind = 'connection' AND level IN ('read','draft','act'))"
)


class Share(Base):
    """An owner's thing (an agent, a skill, a personal collection: kind `wiki`, a memory fact
    or an app connection) shared with an organisation (Everyone), one of its departments, or one
    colleague (`person`: a co-editor of an agent or a skill, always at edit level; never a
    collection). Levels are per kind (`orgs.access.LEVELS`). A connection share may name who
    approves its actions (`approver_id`). Reaches only people in the owner's own organisation:
    see `orgs.access`."""

    __tablename__ = "shares"
    __table_args__ = (
        CheckConstraint(SHARE_KINDS_CHECK, name="ck_shares_kind"),
        CheckConstraint(
            "audience_kind IN ('organisation','department','person')",
            name="ck_shares_audience_kind",
        ),
        CheckConstraint(SHARE_LEVELS_CHECK, name="ck_shares_level"),
        # A co-editor is always at edit level (so memory and connection have no person shares).
        CheckConstraint(
            "audience_kind <> 'person' OR level = 'edit'", name="ck_shares_person_edit"
        ),
        CheckConstraint("approver_id IS NULL OR kind = 'connection'", name="ck_shares_approver"),
        # A collection is shared for use with a group only (migration 0077).
        CheckConstraint(
            "kind <> 'wiki' OR (level = 'use' AND audience_kind <> 'person')",
            name="ck_shares_wiki_use",
        ),
        UniqueConstraint(
            "kind", "thing_id", "audience_kind", "audience_id", name="uq_shares_thing_audience"
        ),
        Index("ix_shares_audience", "audience_kind", "audience_id"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: new_id("shr"))
    kind: Mapped[str] = mapped_column(String)
    thing_id: Mapped[str] = mapped_column(String)
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    audience_kind: Mapped[str] = mapped_column(String)
    audience_id: Mapped[str] = mapped_column(String)
    level: Mapped[str] = mapped_column(String, default="use")
    created_by: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    # Connection shares only: who approves actions (NULL: the owner).
    approver_id: Mapped[str | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), default=None
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
