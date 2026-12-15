from datetime import UTC, datetime
from decimal import Decimal

import httpx
import pytest_asyncio
from sqlalchemy import func, select, update

from zerolag.accounts.admin import disabled_sentence
from zerolag.accounts.models import Invite, LoginAttempt, LoginSession, User
from zerolag.accounts.service import end_sessions
from zerolag.app import create_app
from zerolag.proxy.limits import monthly_cap

PW = "correct-horse-battery"


@pytest_asyncio.fixture
async def db(app):
    async with app.state.sessionmaker() as s:
        yield s


async def _client_for(settings, upstream_mock, fake_target, **changes):
    application = create_app(
        settings.model_copy(update=changes),
        upstream=upstream_mock.client,
        target=fake_target,
        agent_http=fake_target.client(),
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=application), base_url="http://test"
    ) as c:
        yield c
    await application.state.agent_http.aclose()
    await application.state.engine.dispose()


@pytest_asyncio.fixture
async def boss_client(settings, upstream_mock, fake_target):
    async for c in _client_for(settings, upstream_mock, fake_target, admin_emails="boss@x.io"):
        yield c


async def _signup(c, email):
    r = await c.post("/api/auth/signup", json={"email": email, "password": PW})
    assert r.status_code == 201


async def _signup_invited(c, email):
    async with c._transport.app.state.sessionmaker() as s:
        s.add(Invite(email=email))
        await s.commit()
    await _signup(c, email)


async def _disable(app_or_client_db, email):
    await app_or_client_db.execute(
        update(User).where(User.email == email).values(disabled_at=datetime.now(UTC))
    )
    await app_or_client_db.commit()


async def test_disabled_login_refused_with_contact(boss_client):
    await _signup_invited(boss_client, "u@x.io")
    sm = boss_client._transport.app.state.sessionmaker
    async with sm() as s:
        await _disable(s, "u@x.io")
    boss_client.cookies.clear()
    r = await boss_client.post("/api/auth/login", json={"email": "u@x.io", "password": PW})
    assert r.status_code == 403
    assert r.json()["detail"] == "This account is disabled. Contact boss@x.io."
    async with sm() as s:
        failed = await s.scalar(
            select(func.count())
            .select_from(LoginAttempt)
            .where(LoginAttempt.email == "u@x.io", LoginAttempt.succeeded.is_(False))
        )
    assert failed == 0


async def test_disabled_sentence_without_contact(client):
    r = await client.post("/api/auth/signup", json={"email": "u@x.io", "password": PW})
    assert r.status_code == 201
    s = client._transport.app.state.settings
    assert disabled_sentence(s) == "This account is disabled."


async def test_wrong_password_on_disabled_is_still_401(boss_client):
    await _signup_invited(boss_client, "u@x.io")
    sm = boss_client._transport.app.state.sessionmaker
    async with sm() as s:
        await _disable(s, "u@x.io")
    boss_client.cookies.clear()
    r = await boss_client.post(
        "/api/auth/login", json={"email": "u@x.io", "password": "wrong-password-1"}
    )
    assert r.status_code == 401


async def test_existing_cookie_stops_working(client, db):
    await _signup(client, "u@x.io")
    assert (await client.get("/api/auth/me")).status_code == 200
    await _disable(db, "u@x.io")
    assert (await client.get("/api/auth/me")).status_code == 401


async def test_end_sessions_deletes_all(client, db):
    await _signup(client, "u@x.io")
    user = await db.scalar(select(User).where(User.email == "u@x.io"))
    await end_sessions(db, user.id)
    await db.commit()
    assert await db.scalar(select(func.count()).select_from(LoginSession)) == 0
    assert (await client.get("/api/auth/me")).status_code == 401


async def test_me_reports_admin_flags(boss_client):
    await _signup(boss_client, "boss@x.io")
    body = (await boss_client.get("/api/auth/me")).json()
    assert body["is_admin"] is True and body["is_founding_admin"] is True
    assert body["monthly_cap_usd"] is None


async def test_me_plain_user_not_admin(client, db):
    await _signup(client, "u@x.io")
    body = (await client.get("/api/auth/me")).json()
    assert body["is_admin"] is False and body["is_founding_admin"] is False
    await db.execute(update(User).values(is_admin=True, monthly_cap_usd=Decimal(300)))
    await db.commit()
    body = (await client.get("/api/auth/me")).json()
    assert body["is_admin"] is True and body["is_founding_admin"] is False
    assert body["monthly_cap_usd"] == "300.00"


def test_monthly_cap_user_over_default(settings):
    s = settings.model_copy(update={"default_monthly_cap_usd": Decimal(100)})
    assert monthly_cap(User(monthly_cap_usd=Decimal(5)), s) == Decimal(5)
    assert monthly_cap(User(), s) == Decimal(100)
    assert (
        monthly_cap(User(), settings.model_copy(update={"default_monthly_cap_usd": None})) is None
    )
