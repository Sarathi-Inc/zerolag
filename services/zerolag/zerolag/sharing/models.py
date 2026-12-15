"""Sharing: who else can use one agent, and the single-use links that invite them."""

from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import DateTime, ForeignKey, Numeric, String
from sqlalchemy.orm import Mapped, mapped_column

from zerolag.db import Base
from zerolag.ids import new_id


def _now() -> datetime:
    return datetime.now(UTC)


class ProjectCollaborator(Base):
    __tablename__ = "project_collaborators"

    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    added_by: Mapped[str | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), default=None
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class ProjectInviteLink(Base):
    __tablename__ = "project_invite_links"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: new_id("inv"))
    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    # sha256 of the token; the token itself is never stored.
    token_hash: Mapped[str] = mapped_column(String, unique=True)
    created_by: Mapped[str | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), default=None
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_by: Mapped[str | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), default=None
    )
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)


class ProjectShareSettings(Base):
    __tablename__ = "project_share_settings"

    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True
    )
    # What collaborators may cause on this agent per day (None: the default setting).
    helper_allowance_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 6), default=None)
