"""Organisation membership rules: personal orgs, invites, joining with your things, roles and
the last-admin rule."""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from zerolag.accounts.models import User
from zerolag.builder.models import Project
from zerolag.orgs import service
from zerolag.orgs.models import Department, Organisation, OrgInvite, OrgMember
from zerolag.orgs.service import OrgError

ADMIN_ONLY = "Only an organisation admin can do that."
LAST_ADMIN = "Your organisation needs at least one admin. Make someone else an admin first."
ALREADY_IN = "They're already in your organisation."
OTHERS_IN_YOURS = (
    "You can't move to another organisation while others are still in yours. "
    "Remove them or ask them to leave first."
)
EXPIRED = "That invite has expired. Ask for a new one."


@pytest_asyncio.fixture
async def sm(_engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(_engine, expire_on_commit=False)


async def _user(sm, email: str) -> User:
    async with sm() as db:
        u = User(email=email, password_hash="x")
        db.add(u)
        await db.flush()
        await service.create_personal_org(db, u)
        await db.commit()
        return u


async def _join(sm, admin: User, person: User, role: str = "member") -> None:
    """Put `person` in `admin`'s organisation through the real invite flow."""
    async with sm() as db:
        inv = await service.invite(db, admin, person.email, role)
        await db.commit()
    async with sm() as db:
        await service.accept(db, person, inv.id)
        await db.commit()


async def _status(sm, user_id: str) -> OrgMember:
    async with sm() as db:
        return await service.membership(db, user_id)


async def test_signup_creates_personal_org(client, app):
    r = await client.post(
        "/api/auth/signup", json={"email": "alice@example.com", "password": "correct-horse-1"}
    )
    assert r.status_code == 201
    async with app.state.sessionmaker() as db:
        uid = await db.scalar(select(User.id))
        m = await service.membership(db, uid)
        assert m.role == "admin"
        org = await db.get(Organisation, m.org_id)
        assert org.name == "My organisation"
        deps = (await db.scalars(select(Department).where(Department.org_id == m.org_id))).all()
        assert [(d.name, d.is_default) for d in deps] == [("Everyone", True)]


async def test_invite_and_accept_moves_person_with_their_things(sm):
    a = await _user(sm, "a@x.io")
    b = await _user(sm, "b@x.io")
    old_org = (await _status(sm, b.id)).org_id
    async with sm() as db:
        db.add(Project(owner_id=b.id, title="T", prompt="p"))
        await db.commit()
    async with sm() as db:
        inv = await service.invite(db, a, " B@X.io ", "admin")
        await db.commit()
        assert (inv.expires_at - inv.created_at).days == 14
        assert [i.id for i in await service.pending_invites_for(db, b)] == [inv.id]
    async with sm() as db:
        m = await service.accept(db, b, inv.id)
        await db.commit()
    a_org = (await _status(sm, a.id)).org_id
    assert m.org_id == a_org and m.role == "admin"
    async with sm() as db:
        assert await db.get(Organisation, old_org) is None
        assert (await db.scalar(select(Project.owner_id))) == b.id
        assert (await db.get(OrgInvite, inv.id)).accepted_at is not None
        assert await service.pending_invites_for(db, b) == []


async def test_accept_refused_while_others_in_my_org(sm):
    a = await _user(sm, "a@x.io")
    b = await _user(sm, "b@x.io")
    c = await _user(sm, "c@x.io")
    await _join(sm, b, c)  # c now lives in b's organisation
    async with sm() as db:
        inv = await service.invite(db, a, "b@x.io", "member")
        await db.commit()
    async with sm() as db:
        with pytest.raises(OrgError) as e:
            await service.accept(db, b, inv.id)
    assert (e.value.status, e.value.detail) == (409, OTHERS_IN_YOURS)


async def test_accept_wrong_email_is_not_found(sm):
    a = await _user(sm, "a@x.io")
    b = await _user(sm, "b@x.io")
    c = await _user(sm, "c@x.io")
    async with sm() as db:
        inv = await service.invite(db, a, "b@x.io", "member")
        await db.commit()
    async with sm() as db:
        with pytest.raises(OrgError) as e:
            await service.accept(db, c, inv.id)
        assert e.value.status == 404
        with pytest.raises(OrgError) as e:
            await service.decline(db, c, inv.id)
        assert e.value.status == 404
    del b


async def test_expired_invite(sm):
    a = await _user(sm, "a@x.io")
    b = await _user(sm, "b@x.io")
    async with sm() as db:
        inv = await service.invite(db, a, "b@x.io", "member")
        inv.expires_at = datetime.now(UTC) - timedelta(seconds=1)
        await db.commit()
    async with sm() as db:
        with pytest.raises(OrgError) as e:
            await service.accept(db, b, inv.id)
    assert (e.value.status, e.value.detail) == (410, EXPIRED)


async def test_accept_when_the_invite_is_gone_after_the_lock_is_expired_not_500(sm, monkeypatch):
    """The inviting organisation is deleted (cascading the invite) between the load and the lock."""
    a = await _user(sm, "a@x.io")
    b = await _user(sm, "b@x.io")
    async with sm() as db:
        inv = await service.invite(db, a, "b@x.io", "member")
        org_id = inv.org_id
        await db.commit()
    real = service._lock_orgs

    async def lock(db, *org_ids):
        async with sm() as other:
            await other.execute(delete(Organisation).where(Organisation.id == org_id))
            await other.commit()
        await real(db, *org_ids)

    monkeypatch.setattr(service, "_lock_orgs", lock)
    async with sm() as db:
        with pytest.raises(OrgError) as e:
            await service.accept(db, b, inv.id)
    assert (e.value.status, e.value.detail) == (410, EXPIRED)


async def test_revoked_invite_and_reinvite_replaces(sm):
    a = await _user(sm, "a@x.io")
    b = await _user(sm, "b@x.io")
    async with sm() as db:
        first = await service.invite(db, a, "b@x.io", "member")
        second = await service.invite(db, a, "b@x.io", "admin")
        await db.commit()
        assert [i.id for i in await service.pending_invites_for(db, b)] == [second.id]
        await service.revoke_invite(db, a, second.id)
        await db.commit()
    async with sm() as db:
        with pytest.raises(OrgError) as e:
            await service.accept(db, b, second.id)
        assert (e.value.status, e.value.detail) == (410, EXPIRED)
        with pytest.raises(OrgError) as e:
            await service.accept(db, b, first.id)
        assert e.value.status == 410


async def test_decline_marks_invite_revoked(sm):
    a = await _user(sm, "a@x.io")
    b = await _user(sm, "b@x.io")
    async with sm() as db:
        inv = await service.invite(db, a, "b@x.io", "member")
        await service.decline(db, b, inv.id)
        await db.commit()
        assert await service.pending_invites_for(db, b) == []


async def test_member_cannot_invite(sm):
    a = await _user(sm, "a@x.io")
    b = await _user(sm, "b@x.io")
    await _join(sm, a, b)
    async with sm() as db:
        with pytest.raises(OrgError) as e:
            await service.invite(db, b, "z@x.io", "member")
        assert (e.value.status, e.value.detail) == (403, ADMIN_ONLY)
        with pytest.raises(OrgError) as e:
            await service.set_role(db, b, a.id, "member")
        assert e.value.status == 403
        with pytest.raises(OrgError) as e:
            await service.remove_member(db, b, a.id)
        assert e.value.status == 403


async def test_invite_existing_member(sm):
    a = await _user(sm, "a@x.io")
    b = await _user(sm, "b@x.io")
    await _join(sm, a, b)
    async with sm() as db:
        with pytest.raises(OrgError) as e:
            await service.invite(db, a, "B@x.io", "member")
    assert (e.value.status, e.value.detail) == (409, ALREADY_IN)


async def test_last_admin_cannot_leave_or_be_demoted(sm):
    a = await _user(sm, "a@x.io")
    b = await _user(sm, "b@x.io")
    await _join(sm, a, b)
    async with sm() as db:
        for call in (
            service.set_role(db, a, a.id, "member"),
            service.remove_member(db, a, a.id),
            service.leave(db, a),
        ):
            with pytest.raises(OrgError) as e:
                await call
            assert (e.value.status, e.value.detail) == (409, LAST_ADMIN)
    # alone in my own org is also the last admin
    c = await _user(sm, "c@x.io")
    async with sm() as db:
        with pytest.raises(OrgError) as e:
            await service.leave(db, c)
    assert (e.value.status, e.value.detail) == (409, LAST_ADMIN)


async def test_set_role_promotes_then_demote_allowed(sm):
    a = await _user(sm, "a@x.io")
    b = await _user(sm, "b@x.io")
    await _join(sm, a, b)
    async with sm() as db:
        m = await service.set_role(db, a, b.id, "admin")
        assert m.role == "admin"
        m = await service.set_role(db, a, a.id, "member")
        await db.commit()
        assert m.role == "member"


async def test_concurrent_demotion_keeps_one_admin(sm):
    a = await _user(sm, "a@x.io")
    b = await _user(sm, "b@x.io")
    await _join(sm, a, b, "admin")

    async def demote(by: User, target: User):
        async with sm() as db:
            try:
                await service.set_role(db, by, target.id, "member")
                await db.commit()
                return True
            except OrgError as e:
                await db.rollback()
                assert e.status in (403, 409)  # 403: already demoted by the other
                return False

    results = await asyncio.gather(demote(a, b), demote(b, a))
    assert sorted(results) == [False, True]
    async with sm() as db:
        admins = await db.scalar(
            select(func.count()).select_from(OrgMember).where(OrgMember.role == "admin")
        )
        assert admins == 1


async def test_removed_member_gets_personal_org(kdb, sm):
    a = await _user(sm, "a@x.io")
    b = await _user(sm, "b@x.io")
    await _join(sm, a, b)
    async with sm() as db:
        db.add(Project(owner_id=b.id, title="T", prompt="p"))
        await db.commit()
    a_org = (await _status(sm, a.id)).org_id
    async with sm() as db:
        await service.remove_member(db, a, b.id)
        await db.commit()
    m = await _status(sm, b.id)
    assert m.role == "admin" and m.org_id != a_org
    async with sm() as db:
        assert (await db.scalar(select(Project.owner_id))) == b.id
        everyone = await db.scalar(
            select(Department).where(Department.org_id == m.org_id, Department.is_default)
        )
        assert everyone.name == "Everyone"


async def test_member_leaves_to_own_org(kdb, sm):
    a = await _user(sm, "a@x.io")
    b = await _user(sm, "b@x.io")
    await _join(sm, a, b)
    async with sm() as db:
        await service.leave(db, b)
        await db.commit()
    m = await _status(sm, b.id)
    assert m.role == "admin" and m.org_id != (await _status(sm, a.id)).org_id


async def test_remove_member_not_in_org_is_not_found(sm):
    a = await _user(sm, "a@x.io")
    c = await _user(sm, "c@x.io")
    async with sm() as db:
        with pytest.raises(OrgError) as e:
            await service.remove_member(db, a, c.id)
    assert e.value.status == 404
