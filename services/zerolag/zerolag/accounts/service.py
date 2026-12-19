import hashlib
import secrets
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.accounts.models import LoginAttempt, LoginSession, User
from zerolag.accounts.passwords import hash_password, verify_password
from zerolag.config import Settings


class EmailTaken(Exception):
    pass


class InviteOnly(Exception):
    pass


class BadCredentials(Exception):
    pass


class TooManyAttempts(Exception):
    pass


class AccountDisabled(Exception):
    pass


_DUMMY_HASH = hash_password("zerolag-dummy-password")


def normalize_email(raw: str) -> str:
    return raw.strip().lower()


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


async def signup(db: AsyncSession, settings: Settings, email: str, password: str) -> User:
    from zerolag.accounts import invites  # here: invites imports this module

    if not await invites.signup_allowed(db, settings, email):
        raise InviteOnly
    user = User(email=normalize_email(email), password_hash=hash_password(password))
    db.add(user)
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        raise EmailTaken from exc
    from zerolag.orgs.service import create_personal_org  # here: orgs imports this module

    await create_personal_org(db, user)
    return user


async def login(db: AsyncSession, settings: Settings, email: str, password: str) -> str:
    email = normalize_email(email)
    since = datetime.now(UTC) - timedelta(minutes=settings.login_window_minutes)
    failures = await db.scalar(
        select(func.count())
        .select_from(LoginAttempt)
        .where(
            LoginAttempt.email == email,
            LoginAttempt.succeeded.is_(False),
            LoginAttempt.created_at >= since,
        )
    )
    if (failures or 0) >= settings.login_max_failures:
        # Not recorded: a throttled attempt must not extend the lockout.
        raise TooManyAttempts

    user = await db.scalar(select(User).where(User.email == email))
    ok = verify_password(user.password_hash if user else _DUMMY_HASH, password) and user is not None
    db.add(LoginAttempt(email=email, succeeded=ok))
    if not ok:
        await db.commit()  # keep the failure record; the request is about to error out
        raise BadCredentials

    if user.disabled_at is not None:
        # The password was right, so this is not a failed attempt; nothing is recorded.
        await db.rollback()
        raise AccountDisabled

    return await create_session(db, settings, user)


async def end_sessions(db: AsyncSession, user_id: str) -> None:
    await db.execute(delete(LoginSession).where(LoginSession.user_id == user_id))
    await db.flush()


async def create_session(db: AsyncSession, settings: Settings, user: User) -> str:
    token = secrets.token_urlsafe(32)
    db.add(
        LoginSession(
            user_id=user.id,
            token_hash=hash_token(token),
            expires_at=datetime.now(UTC) + timedelta(days=settings.session_days),
        )
    )
    await db.flush()
    return token


async def logout(db: AsyncSession, token: str) -> None:
    session = await db.scalar(
        select(LoginSession).where(LoginSession.token_hash == hash_token(token))
    )
    if session:
        await db.delete(session)
        await db.flush()


async def user_for_token(db: AsyncSession, token: str) -> User | None:
    return await db.scalar(
        select(User)
        .join(LoginSession, LoginSession.user_id == User.id)
        .where(
            LoginSession.token_hash == hash_token(token),
            LoginSession.expires_at > datetime.now(UTC),
            User.disabled_at.is_(None),
        )
    )
