from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import Boolean, DateTime, ForeignKey, Numeric, String, false, true
from sqlalchemy.orm import Mapped, mapped_column

from zerolag.db import Base
from zerolag.ids import new_id


def _now() -> datetime:
    return datetime.now(UTC)


class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: new_id("usr"))
    email: Mapped[str] = mapped_column(String, unique=True)
    password_hash: Mapped[str] = mapped_column(String)
    daily_cap_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 6), default=None)
    # IANA zone (e.g. Asia/Kolkata): set from the browser on first load, editable in Settings.
    # The builder's default for schedules. None: not known yet.
    timezone: Mapped[str | None] = mapped_column(String, default=None)
    # Memory: whether Zerolag remembers facts about this person, and whether it may keep
    # facts in the sensitive categories.
    memory_enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())
    memory_sensitive: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    # The kill switch: no agent of this person improves or releases by itself.
    self_improvement_paused: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false()
    )
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    disabled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    monthly_cap_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 6), default=None)
    # The platform admin's per-person daily cap, kept as a ceiling: an organisation admin
    # can't set this person's share above it (`orgs.service.share_ceiling`). None: no ceiling
    # of their own.
    max_share_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 6), default=None)
    # When memory upkeep last ran for this person.
    memory_upkept_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Invite(Base):
    __tablename__ = "invites"

    email: Mapped[str] = mapped_column(String, primary_key=True)
    invited_by: Mapped[str | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), default=None
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)


class LoginSession(Base):
    __tablename__ = "login_sessions"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: new_id("ses"))
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    token_hash: Mapped[str] = mapped_column(String, unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class LoginAttempt(Base):
    __tablename__ = "login_attempts"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: new_id("la"))
    email: Mapped[str] = mapped_column(String, index=True)
    succeeded: Mapped[bool] = mapped_column(Boolean)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, index=True)
