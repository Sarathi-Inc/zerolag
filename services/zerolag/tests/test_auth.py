from datetime import UTC, datetime, timedelta

import httpx
import pytest_asyncio
from sqlalchemy import select, update

from zerolag.accounts.invites import seed_invites
from zerolag.accounts.models import LoginSession, User
from zerolag.app import create_app

PW = "correct-horse-battery"


async def _signup(client, email="alice@example.com", password=PW):
    return await client.post("/api/auth/signup", json={"email": email, "password": password})


async def test_signup_sets_session_and_me_works(client):
    r = await _signup(client)
    assert r.status_code == 201
    assert r.json()["email"] == "alice@example.com"
    assert "zl_session" in r.cookies
    me = await client.get("/api/auth/me")
    assert me.status_code == 200
    assert me.json()["email"] == "alice@example.com"
    assert me.json()["daily_cap_usd"] == "20.00"


async def test_email_is_normalized(client, app):
    r = await _signup(client, " Alice@Example.com ")
    assert r.status_code == 201
    async with app.state.sessionmaker() as s:
        assert (await s.scalar(select(User.email))) == "alice@example.com"
    client.cookies.clear()
    r = await client.post("/api/auth/login", json={"email": "ALICE@example.COM", "password": PW})
    assert r.status_code == 200
    r = await _signup(client, "alice@EXAMPLE.com")
    assert r.status_code == 409
    assert r.json() == {"detail": "An account with this email already exists"}


async def test_login_wrong_password_is_generic(client):
    await _signup(client)
    client.cookies.clear()
    bad = await client.post(
        "/api/auth/login", json={"email": "alice@example.com", "password": "x" * 12}
    )
    unknown = await client.post(
        "/api/auth/login", json={"email": "nobody@example.com", "password": "x" * 12}
    )
    assert bad.status_code == unknown.status_code == 401
    assert bad.json() == unknown.json() == {"detail": "Email or password is incorrect"}


async def test_login_throttled_after_10_failures(client):
    await _signup(client)
    client.cookies.clear()
    for _ in range(10):
        r = await client.post(
            "/api/auth/login", json={"email": "alice@example.com", "password": "x" * 12}
        )
        assert r.status_code == 401
    r = await client.post("/api/auth/login", json={"email": "alice@example.com", "password": PW})
    assert r.status_code == 429
    assert r.json() == {"detail": "Too many attempts. Try again in a few minutes."}


async def test_logout_invalidates_session(client, app):
    r = await _signup(client)
    token = r.cookies["zl_session"]
    assert (await client.post("/api/auth/logout", json={})).status_code == 204
    client.cookies.clear()
    me = await client.get("/api/auth/me", headers={"Cookie": f"zl_session={token}"})
    assert me.status_code == 401
    async with app.state.sessionmaker() as s:
        assert (await s.scalar(select(LoginSession.id))) is None


async def test_logout_requires_login(client):
    assert (await client.post("/api/auth/logout", json={})).status_code == 401


async def test_logout_unauthenticated_without_content_type_is_401(client):
    assert (await client.post("/api/auth/logout")).status_code == 401


async def test_expired_session_rejected(client, app):
    await _signup(client)
    async with app.state.sessionmaker() as s:
        await s.execute(
            update(LoginSession).values(expires_at=datetime.now(UTC) - timedelta(minutes=1))
        )
        await s.commit()
    assert (await client.get("/api/auth/me")).status_code == 401


async def test_short_password_rejected(client):
    assert (await _signup(client, password="123456789")).status_code == 422


async def test_bad_email_rejected(client):
    assert (await _signup(client, email="nodomain@x")).status_code == 422


async def test_post_without_json_content_type_is_415(client):
    r = await client.post("/api/auth/signup", data={"email": "a@example.com", "password": PW})
    assert r.status_code == 415


async def test_cookie_attributes(client):
    r = await _signup(client)
    c = r.headers["set-cookie"].lower()
    assert "httponly" in c and "samesite=lax" in c and "max-age=2592000" in c


async def test_me_time_zone_starts_empty_and_is_set_by_the_session(client, app):
    await _signup(client, "tz@example.com")
    assert (await client.get("/api/auth/me")).json()["timezone"] is None
    r = await client.patch("/api/auth/me", json={"timezone": "Asia/Kolkata"})
    assert r.status_code == 200 and r.json()["timezone"] == "Asia/Kolkata"
    async with app.state.sessionmaker() as s:
        row = await s.scalar(select(User).where(User.email == "tz@example.com"))
        assert row.timezone == "Asia/Kolkata"
    assert (await client.get("/api/auth/me")).json()["timezone"] == "Asia/Kolkata"


async def test_me_time_zone_rejects_unknown_zones(client):
    await _signup(client, "tz2@example.com")
    for bad in ("Mars/Olympus", "../etc/passwd", "", "x" * 100, 5):
        r = await client.patch("/api/auth/me", json={"timezone": bad})
        assert r.status_code == 422, bad
    assert (await client.get("/api/auth/me")).json()["timezone"] is None


async def test_me_time_zone_needs_a_session_and_json(client):
    r = await client.patch("/api/auth/me", json={"timezone": "UTC"})
    assert r.status_code == 401
    await _signup(client, "tz3@example.com")
    r = await client.patch("/api/auth/me", content=b'{"timezone": "UTC"}')
    assert r.status_code == 415
    r = await client.patch(
        "/api/auth/me", json={"timezone": "UTC"}, headers={"Authorization": "Bearer zlm_x"}
    )
    assert r.status_code == 200  # the cookie decides; a token alone never gets in
    client.cookies.clear()
    r = await client.patch(
        "/api/auth/me", json={"timezone": "UTC"}, headers={"Authorization": "Bearer zlm_x"}
    )
    assert r.status_code == 401


ALLOWLIST = " Bob@Example.com, ,carol@example.com "


@pytest_asyncio.fixture
async def invite_client(app, settings, upstream_mock, fake_target):
    """A second app on the same database whose sign-up is limited to ALLOWLIST."""
    limited_settings = settings.model_copy(update={"signup_emails": ALLOWLIST})
    limited = create_app(
        limited_settings,
        upstream=upstream_mock.client,
        target=fake_target,
        agent_http=fake_target.client(),
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=limited), base_url="http://test"
    ) as c:
        yield c
    await limited.state.agent_http.aclose()
    await limited.state.engine.dispose()


async def test_signup_allowlist_lets_listed_email_in(invite_client, app, settings):
    async with app.state.sessionmaker() as s:  # the app's startup seeds the allowlist
        await seed_invites(s, settings.model_copy(update={"signup_emails": ALLOWLIST}))
        await s.commit()
    r = await _signup(invite_client, "bob@example.com")
    assert r.status_code == 201


async def test_signup_allowlist_refuses_others(invite_client, app):
    r = await _signup(invite_client, "alice@example.com")
    assert r.status_code == 403
    assert r.json() == {"detail": "Sign-up is by invitation only."}
    async with app.state.sessionmaker() as s:
        assert (await s.scalar(select(User.id))) is None


async def test_signup_allowlist_refuses_existing_unlisted_email_with_403(client, invite_client):
    assert (await _signup(client)).status_code == 201
    r = await _signup(invite_client)
    assert r.status_code == 403


async def test_login_not_gated_by_allowlist(client, invite_client):
    assert (await _signup(client)).status_code == 201
    r = await invite_client.post(
        "/api/auth/login", json={"email": "alice@example.com", "password": PW}
    )
    assert r.status_code == 200


async def test_me_gives_the_public_gateway_address(client, app, monkeypatch):
    monkeypatch.setattr(app.state.settings, "public_base_url", "https://api.example.com/")
    await _signup(client, "gw@example.com")
    assert (await client.get("/api/auth/me")).json()[
        "gateway_url"
    ] == "https://api.example.com/gateway"
