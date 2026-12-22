"""Departments: Everyone is always there, names are unique, and leaving drops department rows.
Also the hardened membership lock and the eval helpers' personal organisations."""

import pytest
import pytest_asyncio
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from zerolag.accounts.models import User
from zerolag.orgs import service
from zerolag.orgs.models import DepartmentMember, OrgMember
from zerolag.orgs.service import OrgError

DUPLICATE = "There's already a department with that name."
EVERYONE_FIXED = (
    "Everyone always includes the whole organisation, so it can't be renamed or removed."
)
ADMIN_ONLY = "Only an organisation admin can do that."
NOT_IN_ORG = "Everyone here must be in your organisation."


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


async def _join(sm, admin: User, person: User) -> None:
    async with sm() as db:
        inv = await service.invite(db, admin, person.email, "member")
        await db.commit()
    async with sm() as db:
        await service.accept(db, person, inv.id)
        await db.commit()


async def _everyone_id(sm, user: User) -> str:
    async with sm() as db:
        deps = await service.departments_of(db, user.id)
        return next(d.id for d in deps if d.is_default)


async def test_create_rename_delete(kdb, sm):
    admin = await _user(sm, "a@example.com")
    async with sm() as db:
        d = await service.create_department(db, admin, "  Sales  ")
        await db.commit()
        assert d.name == "Sales"
    async with sm() as db:
        d = await service.rename_department(db, admin, d.id, "Support")
        await db.commit()
        assert d.name == "Support"
    async with sm() as db:
        await service.delete_department(db, admin, d.id)
        await db.commit()
    async with sm() as db:
        names = [x.name for x in await service.departments_of(db, admin.id)]
        assert names == ["Everyone"]


@pytest.mark.parametrize("name", ["", "   ", "x" * 61])
async def test_name_length(sm, name):
    admin = await _user(sm, "len@example.com")
    async with sm() as db:
        with pytest.raises(OrgError) as e:
            await service.create_department(db, admin, name)
        assert e.value.status == 422


async def test_duplicate_name_409(sm):
    admin = await _user(sm, "dup@example.com")
    async with sm() as db:
        await service.create_department(db, admin, "Sales")
        await db.commit()
    async with sm() as db:
        with pytest.raises(OrgError) as e:
            await service.create_department(db, admin, "sales")
        assert (e.value.status, e.value.detail) == (409, DUPLICATE)
    async with sm() as db:
        with pytest.raises(OrgError) as e:
            await service.create_department(db, admin, "EVERYONE")
        assert e.value.status == 409
    async with sm() as db:
        other = await service.create_department(db, admin, "Ops")
        await db.commit()
        with pytest.raises(OrgError) as e:
            await service.rename_department(db, admin, other.id, "SALES")
        assert (e.value.status, e.value.detail) == (409, DUPLICATE)


async def test_everyone_cannot_be_renamed_or_removed(sm):
    admin = await _user(sm, "ev@example.com")
    eid = await _everyone_id(sm, admin)
    async with sm() as db:
        with pytest.raises(OrgError) as e:
            await service.rename_department(db, admin, eid, "All")
        assert (e.value.status, e.value.detail) == (409, EVERYONE_FIXED)
    async with sm() as db:
        with pytest.raises(OrgError) as e:
            await service.delete_department(db, admin, eid)
        assert (e.value.status, e.value.detail) == (409, EVERYONE_FIXED)


async def test_members_must_be_in_org(sm):
    admin = await _user(sm, "m1@example.com")
    outsider = await _user(sm, "m2@example.com")
    async with sm() as db:
        d = await service.create_department(db, admin, "Sales")
        await db.commit()
        with pytest.raises(OrgError) as e:
            await service.set_department_members(db, admin, d.id, [outsider.id])
        assert (e.value.status, e.value.detail) == (422, NOT_IN_ORG)


async def test_set_members_replaces(kdb, sm):
    admin = await _user(sm, "s1@example.com")
    p = await _user(sm, "s2@example.com")
    await _join(sm, admin, p)
    async with sm() as db:
        d = await service.create_department(db, admin, "Sales")
        got = await service.set_department_members(db, admin, d.id, [p.id, p.id, admin.id])
        await db.commit()
        assert sorted(got) == sorted([p.id, admin.id])
    async with sm() as db:
        got = await service.set_department_members(db, admin, d.id, [p.id])
        await db.commit()
        assert got == [p.id]


async def test_departments_of_includes_everyone(sm):
    admin = await _user(sm, "o1@example.com")
    p = await _user(sm, "o2@example.com")
    await _join(sm, admin, p)
    async with sm() as db:
        d = await service.create_department(db, admin, "Sales")
        await service.create_department(db, admin, "Ops")
        await service.set_department_members(db, admin, d.id, [p.id])
        await db.commit()
    async with sm() as db:
        names = [x.name for x in await service.departments_of(db, p.id)]
        assert names == ["Everyone", "Sales"]
        names = [x.name for x in await service.departments_of(db, admin.id)]
        assert names == ["Everyone"]


async def test_leaving_drops_department_rows(kdb, sm):
    admin = await _user(sm, "l1@example.com")
    p = await _user(sm, "l2@example.com")
    q = await _user(sm, "l3@example.com")
    await _join(sm, admin, p)
    await _join(sm, admin, q)
    async with sm() as db:
        d = await service.create_department(db, admin, "Sales")
        await service.set_department_members(db, admin, d.id, [p.id, q.id])
        await db.commit()
    async with sm() as db:
        await service.leave(db, p)
        await db.commit()
    async with sm() as db:
        await service.remove_member(db, admin, q.id)
        await db.commit()
    async with sm() as db:
        rows = (await db.scalars(select(DepartmentMember))).all()
        assert [r for r in rows if r.user_id in (p.id, q.id)] == []


async def test_moving_organisation_drops_department_rows(sm):
    admin = await _user(sm, "mv1@example.com")
    mover = await _user(sm, "mv2@example.com")
    other = await _user(sm, "mv3@example.com")
    # A stale department row on the mover's own personal org's department.
    async with sm() as db:
        mover_dep = await service.create_department(db, mover, "Mine")
        await service.set_department_members(db, mover, mover_dep.id, [mover.id])
        await db.commit()
    await _join(sm, other, mover)
    async with sm() as db:
        rows = (
            await db.scalars(select(DepartmentMember).where(DepartmentMember.user_id == mover.id))
        ).all()
        assert rows == []
    assert admin is not None


async def test_member_cannot_manage_departments(sm):
    admin = await _user(sm, "c1@example.com")
    p = await _user(sm, "c2@example.com")
    await _join(sm, admin, p)
    async with sm() as db:
        d = await service.create_department(db, admin, "Sales")
        await db.commit()
    for call in (
        lambda db: service.create_department(db, p, "X"),
        lambda db: service.rename_department(db, p, d.id, "Y"),
        lambda db: service.delete_department(db, p, d.id),
        lambda db: service.set_department_members(db, p, d.id, [p.id]),
    ):
        async with sm() as db:
            with pytest.raises(OrgError) as e:
                await call(db)
            assert (e.value.status, e.value.detail) == (403, ADMIN_ONLY)


async def test_other_orgs_department_is_404(sm):
    a = await _user(sm, "x1@example.com")
    b = await _user(sm, "x2@example.com")
    async with sm() as db:
        d = await service.create_department(db, a, "Sales")
        await db.commit()
    async with sm() as db:
        with pytest.raises(OrgError) as e:
            await service.rename_department(db, b, d.id, "Hack")
        assert e.value.status == 404


async def test_locked_membership_follows_a_move(sm, monkeypatch):
    """If the person moves organisation between the read and the lock, the function locks the
    new organisation too and returns the membership in it."""
    a = await _user(sm, "k1@example.com")
    b = await _user(sm, "k2@example.com")
    async with sm() as db:
        b_org = (await service.membership(db, b.id)).org_id
    locked: list[tuple[str, ...]] = []
    real = service._lock_orgs
    moved = False

    async def lock(db, *org_ids):
        nonlocal moved
        locked.append(org_ids)
        await real(db, *org_ids)
        if not moved:
            moved = True
            async with sm() as other:
                await other.execute(
                    update(OrgMember).where(OrgMember.user_id == a.id).values(org_id=b_org)
                )
                await other.commit()

    monkeypatch.setattr(service, "_lock_orgs", lock)
    async with sm() as db:
        m = await service._locked_membership(db, a.id)
        assert m.org_id == b_org
        assert locked[-1] == (b_org,)
        assert len(locked) == 2


async def test_eval_owner_helpers_give_an_organisation(sm, app):
    import types

    from zerolag.evals import handoffs, loop

    fake = types.SimpleNamespace(state=types.SimpleNamespace(sessionmaker=sm))
    h = handoffs._owner
    for fn, case in (
        (h, types.SimpleNamespace(id="c1")),
        (loop._owner, types.SimpleNamespace(id="c2")),
    ):
        uid = await fn(fake, case)
        async with sm() as db:
            assert (await service.membership(db, uid)).role == "admin"
