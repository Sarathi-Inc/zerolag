import asyncio

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import select
from test_route_sweep import _PARAM, _api_routes

from zerolag.accounts.invites import add_invite
from zerolag.accounts.models import Invite, LoginSession, User
from zerolag.app import create_app

PW = "correct-horse-battery"


@pytest_asyncio.fixture
async def app2(settings, upstream_mock, fake_target):
    application = create_app(
        settings.model_copy(update={"admin_emails": "boss@x.io"}),
        upstream=upstream_mock.client,
        target=fake_target,
        agent_http=fake_target.client(),
    )
    yield application
    await application.state.agent_http.aclose()
    await application.state.engine.dispose()


@pytest_asyncio.fixture
async def db(app2):
    async with app2.state.sessionmaker() as s:
        yield s


def _new(app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


async def _signed_in(app, email):
    async with app.state.sessionmaker() as s:
        s.add(Invite(email=email))
        await s.commit()
    c = _new(app)
    r = await c.post("/api/auth/signup", json={"email": email, "password": PW})
    assert r.status_code == 201, r.text
    return c, r.json()["id"]


@pytest_asyncio.fixture
async def founder(app2):
    c, uid = await _signed_in(app2, "boss@x.io")
    yield c, uid
    await c.aclose()


@pytest_asyncio.fixture
async def plain(app2):
    c, uid = await _signed_in(app2, "plain@x.io")
    yield c, uid
    await c.aclose()


@pytest_asyncio.fixture
async def promoted(app2, db):
    c, uid = await _signed_in(app2, "deputy@x.io")
    u = await db.get(User, uid)
    u.is_admin = True
    await db.commit()
    yield c, uid
    await c.aclose()


async def _fresh(db, uid):
    await db.rollback()
    return await db.scalar(
        select(User).where(User.id == uid).execution_options(populate_existing=True)
    )


async def test_non_admin_gets_403(app2, plain):
    """Every /api/admin/* route, every method, refuses a signed-in plain user."""
    c, _ = plain
    routes = [(m, p) for m, p in _api_routes(app2) if p.startswith("/api/admin/")]
    assert {m for m, _ in routes} >= {"GET", "POST", "DELETE", "PATCH"}
    for method, path in routes:
        url = _PARAM.sub("x", path)
        r = await c.request(method, url, json={}, headers={"Content-Type": "application/json"})
        assert r.status_code == 403, f"{method} {path} -> {r.status_code}"
        assert r.json()["detail"] == "Only admins can do that."


async def test_signed_out_gets_401(app2):
    async with _new(app2) as c:
        assert (await c.get("/api/admin/users")).status_code == 401


async def test_invite_add_list_remove(founder):
    c, _ = founder
    r = await c.post("/api/admin/invites", json={"email": " New@X.io "})
    assert r.status_code == 201
    body = r.json()
    assert body["email"] == "new@x.io" and body["signed_up"] is False
    assert body["invited_by"] == "boss@x.io"
    listed = (await c.get("/api/admin/invites")).json()["invites"]
    assert "new@x.io" in [i["email"] for i in listed]
    assert (await c.delete("/api/admin/invites/new@x.io")).status_code == 204
    listed = (await c.get("/api/admin/invites")).json()["invites"]
    assert "new@x.io" not in [i["email"] for i in listed]
    r = await c.delete("/api/admin/invites/new@x.io")
    assert r.status_code == 404 and r.json()["detail"] == "That email isn't invited."


async def test_invite_bad_email_is_400(founder):
    c, _ = founder
    r = await c.post("/api/admin/invites", json={"email": "nope"})
    assert r.status_code == 400
    assert r.json()["detail"] == "Enter a valid email address."


async def test_invite_again_is_idempotent(founder):
    c, _ = founder
    assert (await c.post("/api/admin/invites", json={"email": "a@x.io"})).status_code == 201
    assert (await c.post("/api/admin/invites", json={"email": "a@x.io"})).status_code == 201


async def test_add_invite_concurrent_same_email(app2, db):
    async with app2.state.sessionmaker() as s:
        s.add(User(email="by@x.io", password_hash="x"))
        await s.commit()
        by = await s.scalar(select(User).where(User.email == "by@x.io"))

    async def one():
        async with app2.state.sessionmaker() as s:
            await add_invite(s, "race@x.io", by)
            await s.commit()

    await asyncio.gather(*(one() for _ in range(6)))
    rows = (await db.scalars(select(Invite).where(Invite.email == "race@x.io"))).all()
    assert len(rows) == 1 and rows[0].removed_at is None


async def test_users_list_shape(founder, plain):
    c, _ = founder
    users = (await c.get("/api/admin/users")).json()["users"]
    by = {u["email"]: u for u in users}
    assert [u["email"] for u in users] == ["boss@x.io", "plain@x.io"]
    f = by["boss@x.io"]
    assert set(f) == {
        "id",
        "email",
        "created_at",
        "is_admin",
        "is_founding_admin",
        "disabled",
        "daily_cap_usd",
        "daily_cap_is_default",
        "monthly_cap_usd",
        "monthly_cap_is_default",
        "spent_today_usd",
        "spent_month_usd",
    }
    assert f["is_admin"] and f["is_founding_admin"] and not f["disabled"]
    assert by["plain@x.io"]["is_admin"] is False
    assert f["daily_cap_usd"] == "20.00" and f["daily_cap_is_default"] is True
    assert f["monthly_cap_usd"] is None and f["monthly_cap_is_default"] is True
    assert f["spent_today_usd"] == "0.00"


async def test_promoted_admin_cannot_touch_limits(promoted, plain, db):
    c, _ = promoted
    _, uid = plain
    r = await c.patch(f"/api/admin/users/{uid}", json={"is_admin": True, "daily_cap_usd": "50"})
    assert r.status_code == 403
    assert r.json()["detail"] == "Only founding admins can change spending limits."
    u = await _fresh(db, uid)
    assert u.is_admin is False and u.daily_cap_usd is None


async def test_founder_sets_and_resets_limits(founder, plain):
    c, _ = founder
    _, uid = plain
    r = await c.patch(
        f"/api/admin/users/{uid}", json={"daily_cap_usd": "50", "monthly_cap_usd": "300"}
    )
    assert r.status_code == 200
    j = r.json()
    assert j["daily_cap_usd"] == "50.00" and j["daily_cap_is_default"] is False
    assert j["monthly_cap_usd"] == "300.00" and j["monthly_cap_is_default"] is False
    # Absent = unchanged.
    j = (await c.patch(f"/api/admin/users/{uid}", json={"daily_cap_usd": None})).json()
    assert j["daily_cap_is_default"] is True and j["daily_cap_usd"] == "20.00"
    assert j["monthly_cap_usd"] == "300.00"
    j = (await c.patch(f"/api/admin/users/{uid}", json={"monthly_cap_usd": None})).json()
    assert j["monthly_cap_is_default"] is True and j["monthly_cap_usd"] is None


async def test_cap_out_of_range_is_422(founder, plain):
    c, _ = founder
    _, uid = plain
    for v in ("-1", "10001"):
        r = await c.patch(f"/api/admin/users/{uid}", json={"daily_cap_usd": v})
        assert r.status_code == 422
    r = await c.patch(f"/api/admin/users/{uid}", json={"daily_cap_usd": "0"})
    assert r.status_code == 200


async def test_cannot_disable_founder_or_self(founder, promoted, db):
    fc, fid = founder
    pc, pid = promoted
    r = await pc.patch(f"/api/admin/users/{fid}", json={"disabled": True})
    assert r.status_code == 403
    assert r.json()["detail"] == "Founding admins can't be changed here."
    r = await fc.patch(f"/api/admin/users/{fid}", json={"is_admin": False})
    assert r.json()["detail"] == "Founding admins can't be changed here."
    r = await pc.patch(f"/api/admin/users/{pid}", json={"disabled": True})
    assert r.status_code == 403
    assert r.json()["detail"] == "You can't change your own admin access or disable yourself."
    r = await pc.patch(f"/api/admin/users/{pid}", json={"is_admin": False})
    assert r.status_code == 403
    u = await _fresh(db, pid)
    assert u.disabled_at is None and u.is_admin is True


async def test_unknown_user_404(founder):
    c, _ = founder
    r = await c.patch("/api/admin/users/usr_nope", json={"disabled": True})
    assert r.status_code == 404 and r.json()["detail"] == "No such user."


async def test_disable_signs_user_out_and_enable(app2, founder, plain, db):
    c, _ = founder
    pc, uid = plain
    assert (await pc.get("/api/auth/me")).status_code == 200
    j = (await c.patch(f"/api/admin/users/{uid}", json={"disabled": True})).json()
    assert j["disabled"] is True
    assert (await pc.get("/api/auth/me")).status_code == 401
    n = len((await db.scalars(select(LoginSession).where(LoginSession.user_id == uid))).all())
    assert n == 0
    j = (await c.patch(f"/api/admin/users/{uid}", json={"disabled": False})).json()
    assert j["disabled"] is False
    r = await pc.post("/api/auth/login", json={"email": "plain@x.io", "password": PW})
    assert r.status_code == 200


async def test_promoted_admin_can_promote_and_disable_others(promoted, plain, db):
    c, _ = promoted
    _, uid = plain
    j = (await c.patch(f"/api/admin/users/{uid}", json={"is_admin": True})).json()
    assert j["is_admin"] is True and j["is_founding_admin"] is False
    j = (
        await c.patch(f"/api/admin/users/{uid}", json={"is_admin": False, "disabled": True})
    ).json()
    assert j["is_admin"] is False and j["disabled"] is True
    u = await _fresh(db, uid)
    assert u.disabled_at is not None


async def test_patch_requires_json(founder, plain):
    c, _ = founder
    _, uid = plain
    r = await c.patch(
        f"/api/admin/users/{uid}", content=b"{}", headers={"Content-Type": "text/plain"}
    )
    assert r.status_code == 415


@pytest.mark.parametrize("path", ["/api/admin/invites"])
async def test_bad_email_not_stored(founder, db, path):
    c, _ = founder
    await c.post(path, json={"email": "x@@y"})
    assert await db.scalar(select(Invite).where(Invite.email == "x@@y")) is None


async def test_the_api_lifespan_seeds_signup_emails(settings, upstream_mock, fake_target):
    application = create_app(
        settings.model_copy(update={"signup_emails": "Seed-One@x.io, seed-two@x.io"}),
        upstream=upstream_mock.client,
        target=fake_target,
        agent_http=fake_target.client(),
    )
    try:
        seeded = Invite.email.in_(["seed-one@x.io", "seed-two@x.io"])
        async with (
            application.router.lifespan_context(application),
            application.state.sessionmaker() as s,
        ):
            emails = set(await s.scalars(select(Invite.email).where(seeded)))
        assert emails == {"seed-one@x.io", "seed-two@x.io"}
    finally:
        await application.state.agent_http.aclose()
        await application.state.engine.dispose()
