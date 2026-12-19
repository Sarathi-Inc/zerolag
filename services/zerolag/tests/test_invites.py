from datetime import UTC, datetime

import httpx
import pytest_asyncio
from sqlalchemy import select

from zerolag.accounts.invites import (
    add_invite,
    list_invites,
    remove_invite,
    seed_invites,
    signup_allowed,
)
from zerolag.accounts.models import Invite, User
from zerolag.app import create_app

PW = "correct-horse-battery"


@pytest_asyncio.fixture
async def db(app):
    async with app.state.sessionmaker() as s:
        yield s


async def _signup(c, email):
    return await c.post("/api/auth/signup", json={"email": email, "password": PW})


async def _invite(db, email, removed=False):
    db.add(Invite(email=email, removed_at=datetime.now(UTC) if removed else None))
    await db.commit()


async def _client_for(settings, upstream_mock, fake_target, **update):
    application = create_app(
        settings.model_copy(update=update),
        upstream=upstream_mock.client,
        target=fake_target,
        agent_http=fake_target.client(),
    )
    return application


async def test_invited_email_may_sign_up_any_case(client, db):
    await _invite(db, "jay@x.io")
    r = await _signup(client, " Jay@X.io ")
    assert r.status_code == 201


async def test_uninvited_refused_once_any_invite_exists(client, db):
    await _invite(db, "a@x.io")
    r = await _signup(client, "b@x.io")
    assert r.status_code == 403 and r.json()["detail"] == "Sign-up is by invitation only."


async def test_open_when_nothing_configured(client):
    assert (await _signup(client, "any@x.io")).status_code == 201


async def test_founding_admin_may_sign_up_without_invite(settings, upstream_mock, fake_target, db):
    await _invite(db, "a@x.io")
    application = await _client_for(settings, upstream_mock, fake_target, admin_emails="boss@x.io")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=application), base_url="http://test"
    ) as c:
        assert (await _signup(c, "Boss@x.io")).status_code == 201
        assert (await _signup(c, "other@x.io")).status_code == 403
    await application.state.agent_http.aclose()
    await application.state.engine.dispose()


async def test_closed_when_only_admins_configured(settings, db):
    s = settings.model_copy(update={"admin_emails": "boss@x.io"})
    assert not await signup_allowed(db, s, "x@y.io")
    assert await signup_allowed(db, s, "boss@x.io")


async def test_seed_adds_missing_and_skips_removed(db, settings):
    s = settings.model_copy(update={"signup_emails": "a@x.io, B@x.io"})
    await _invite(db, "b@x.io", removed=True)
    assert await seed_invites(db, s) == 1
    assert await seed_invites(db, s) == 0
    assert await signup_allowed(db, s, "a@x.io")
    assert not await signup_allowed(db, s, "b@x.io")


async def test_removing_invite_keeps_existing_account(client, db):
    await _invite(db, "jay@x.io")
    assert (await _signup(client, "jay@x.io")).status_code == 201
    assert await remove_invite(db, "Jay@x.io")
    await db.commit()
    client.cookies.clear()
    r = await client.post("/api/auth/login", json={"email": "jay@x.io", "password": PW})
    assert r.status_code == 200


async def test_add_remove_list(client, db):
    assert (await _signup(client, "boss@x.io")).status_code == 201
    boss = await db.scalar(select(User).where(User.email == "boss@x.io"))
    inv = await add_invite(db, " New@X.io ", boss)
    assert inv.email == "new@x.io"
    again = await add_invite(db, "new@x.io", boss)
    assert again.created_at == inv.created_at
    rows = await list_invites(db)
    assert rows[0]["email"] == "new@x.io"
    assert rows[0]["invited_by"] == "boss@x.io"
    assert rows[0]["signed_up"] is False
    assert await remove_invite(db, "new@x.io")
    assert not await remove_invite(db, "new@x.io")
    assert await list_invites(db) == []
    back = await add_invite(db, "new@x.io", boss)
    assert back.removed_at is None
    assert len(await list_invites(db)) == 1


async def test_pending_org_invite_does_not_open_an_invite_only_signup(client, db):
    """Ruling: an organisation invite is not a sign-up invite. On an invite-only Zerolag, an
    email with a pending organisation invite is still refused."""
    from zerolag.orgs import service

    await _invite(db, "someone@x.io")  # invite-only now
    assert (await _signup(client, "boss@x.io")).status_code == 403  # not allowed: no invite
    # Make boss a real user elsewhere is impossible, so use an existing member to invite.
    await _invite(db, "boss@x.io")
    assert (await _signup(client, "boss@x.io")).status_code == 201
    boss = await db.scalar(select(User).where(User.email == "boss@x.io"))
    await service.invite(db, boss, "outsider@x.io", "member")
    await db.commit()
    r = await _signup(client, "outsider@x.io")
    assert r.status_code == 403 and r.json()["detail"] == "Sign-up is by invitation only."
