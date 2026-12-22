"""Shares: who a share reaches, who may share and withdraw, and that access follows
membership at once."""

import pytest
import pytest_asyncio
from sqlalchemy import delete, select

from zerolag.accounts.models import User
from zerolag.builder.models import Project
from zerolag.orgs import service, shares
from zerolag.orgs.access import can, share_level, visible_ids
from zerolag.orgs.models import DepartmentMember, Share
from zerolag.orgs.service import OrgError
from zerolag.sharing.models import ProjectCollaborator


@pytest_asyncio.fixture
async def db(app):
    async with app.state.sessionmaker() as s:
        yield s


async def _user(db, email: str) -> User:
    u = User(email=email, password_hash="x")
    db.add(u)
    await db.flush()
    await service.create_personal_org(db, u)
    return u


async def _colleague(db, owner: User, email: str, role="member") -> User:
    u = await _user(db, email)
    inv = await service.invite(db, owner, email, role)
    await service.accept(db, u, inv.id)
    return u


async def _agent(db, owner: User) -> Project:
    p = Project(owner_id=owner.id, kind="agent", title="T", prompt="p")
    db.add(p)
    await db.flush()
    return p


async def _everyone(db, user: User) -> str:
    return (await service.membership(db, user.id)).org_id


async def _allowed(db, user: User, p: Project) -> set[str]:
    return {
        a for a in ("use", "edit", "manage") if await can(db, user, a, "agent", p.owner_id, p.id)
    }


async def test_org_share_reaches_member(db):
    priya = await _user(db, "priya@x.io")
    rahul = await _colleague(db, priya, "rahul@x.io")
    p = await _agent(db, priya)
    assert await _allowed(db, rahul, p) == set()
    await shares.share(db, priya, "agent", p.id, "organisation", await _everyone(db, priya))
    assert await _allowed(db, rahul, p) == {"use"}
    assert await share_level(db, rahul, "agent", priya.id, p.id) == "use"
    assert await share_level(db, priya, "agent", priya.id, p.id) == "owner"


async def test_department_share_reaches_only_its_members(db):
    priya = await _user(db, "priya@x.io")
    rahul = await _colleague(db, priya, "rahul@x.io")
    sam = await _colleague(db, priya, "sam@x.io")
    sales = await service.create_department(db, priya, "Sales")
    await service.set_department_members(db, priya, sales.id, [rahul.id])
    p = await _agent(db, priya)
    await shares.share(db, priya, "agent", p.id, "department", sales.id)
    assert await _allowed(db, rahul, p) == {"use"}
    assert await _allowed(db, sam, p) == set()


async def test_share_never_reaches_other_org(db):
    priya = await _user(db, "priya@x.io")
    p = await _agent(db, priya)
    sales = await service.create_department(db, priya, "Sales")
    await shares.share(db, priya, "agent", p.id, "organisation", await _everyone(db, priya))
    await shares.share(db, priya, "agent", p.id, "department", sales.id)
    # another organisation, with a department of the same name and its Everyone
    other = await _user(db, "other@x.io")
    other_sales = await service.create_department(db, other, "Sales")
    await service.set_department_members(db, other, other_sales.id, [other.id])
    assert await _allowed(db, other, p) == set()
    assert await visible_ids(db, other, "agent") == {}
    # and the owner can't share into someone else's organisation or department
    for kind, aid in (
        ("organisation", await _everyone(db, other)),
        ("department", other_sales.id),
    ):
        with pytest.raises(OrgError) as e:
            await shares.share(db, priya, "agent", p.id, kind, aid)
        assert (e.value.status, e.value.detail) == (404, "Not found")


async def test_leaving_org_drops_access_immediately(kdb, db):
    priya = await _user(db, "priya@x.io")
    rahul = await _colleague(db, priya, "rahul@x.io")
    sales = await service.create_department(db, priya, "Sales")
    await service.set_department_members(db, priya, sales.id, [rahul.id])
    p = await _agent(db, priya)
    await shares.share(db, priya, "agent", p.id, "department", sales.id)
    await shares.share(db, priya, "agent", p.id, "organisation", await _everyone(db, priya))
    assert await _allowed(db, rahul, p) == {"use"}
    await service.leave(db, rahul)
    assert await _allowed(db, rahul, p) == set()
    assert await visible_ids(db, rahul, "agent") == {}


async def test_owner_leaving_org_stops_the_share_reaching_colleagues(kdb, db):
    priya = await _user(db, "priya@x.io")
    rahul = await _colleague(db, priya, "rahul@x.io")
    await service.set_role(db, priya, rahul.id, "admin")
    p = await _agent(db, priya)
    await shares.share(db, priya, "agent", p.id, "organisation", await _everyone(db, priya))
    await service.leave(db, priya)
    assert await _allowed(db, rahul, p) == set()


async def test_withdraw_by_owner_and_by_org_admin_not_by_member(db):
    priya = await _user(db, "priya@x.io")
    rahul = await _colleague(db, priya, "rahul@x.io")
    boss = await _colleague(db, priya, "boss@x.io", role="admin")
    p = await _agent(db, priya)
    org_id = await _everyone(db, priya)
    s = await shares.share(db, priya, "agent", p.id, "organisation", org_id)
    with pytest.raises(OrgError) as e:
        await shares.withdraw(db, rahul, s.id)
    assert e.value.status == 404
    assert await _allowed(db, rahul, p) == {"use"}
    await shares.withdraw(db, boss, s.id)  # an org admin
    assert await _allowed(db, rahul, p) == set()
    s = await shares.share(db, priya, "agent", p.id, "organisation", org_id)
    await shares.withdraw(db, priya, s.id)  # the owner
    assert await shares.shares_of(db, "agent", p.id) == []
    with pytest.raises(OrgError):
        await shares.withdraw(db, priya, "shr_nope")
    # an admin of another organisation can't
    other = await _user(db, "other@x.io")
    s = await shares.share(db, priya, "agent", p.id, "organisation", org_id)
    with pytest.raises(OrgError):
        await shares.withdraw(db, other, s.id)


async def test_only_owner_can_share(db):
    priya = await _user(db, "priya@x.io")
    rahul = await _colleague(db, priya, "rahul@x.io")
    boss = await _colleague(db, priya, "boss@x.io", role="admin")
    p = await _agent(db, priya)
    org_id = await _everyone(db, priya)
    for who in (rahul, boss):
        with pytest.raises(OrgError) as e:
            await shares.share(db, who, "agent", p.id, "organisation", org_id)
        assert (e.value.status, e.value.detail) == (404, "Not found")
    # a collaborator can't either, and the Assistant row isn't an agent
    db.add(ProjectCollaborator(project_id=p.id, user_id=rahul.id, added_by=priya.id))
    await db.flush()
    with pytest.raises(OrgError):
        await shares.share(db, rahul, "agent", p.id, "organisation", org_id)
    other_kind = Project(owner_id=priya.id, kind="assistant", title="T", prompt="p")
    db.add(other_kind)
    await db.flush()
    with pytest.raises(OrgError):
        await shares.share(db, priya, "agent", other_kind.id, "organisation", org_id)


async def test_everyone_department_is_stored_as_organisation_and_repeat_updates(db):
    priya = await _user(db, "priya@x.io")
    p = await _agent(db, priya)
    everyone = next(d for d in await service.departments_of(db, priya.id) if d.is_default)
    s1 = await shares.share(db, priya, "agent", p.id, "department", everyone.id)
    assert (s1.audience_kind, s1.audience_id) == ("organisation", await _everyone(db, priya))
    s2 = await shares.share(db, priya, "agent", p.id, "organisation", s1.audience_id, "edit")
    assert s2.id == s1.id and s2.level == "edit"
    assert len(await shares.shares_of(db, "agent", p.id)) == 1


async def test_use_does_not_grant_edit_or_manage(db):
    priya = await _user(db, "priya@x.io")
    rahul = await _colleague(db, priya, "rahul@x.io")
    p = await _agent(db, priya)
    s = await shares.share(db, priya, "agent", p.id, "organisation", await _everyone(db, priya))
    assert await _allowed(db, rahul, p) == {"use"}
    s.level = "edit"
    await db.flush()
    assert await _allowed(db, rahul, p) == {"use", "edit"}
    assert await share_level(db, rahul, "agent", priya.id, p.id) == "edit"


async def test_highest_level_wins_across_shares(db):
    priya = await _user(db, "priya@x.io")
    rahul = await _colleague(db, priya, "rahul@x.io")
    sales = await service.create_department(db, priya, "Sales")
    await service.set_department_members(db, priya, sales.id, [rahul.id])
    p = await _agent(db, priya)
    await shares.share(db, priya, "agent", p.id, "organisation", await _everyone(db, priya))
    await shares.share(db, priya, "agent", p.id, "department", sales.id, "edit")
    assert await visible_ids(db, rahul, "agent") == {p.id: "edit"}
    await db.execute(delete(DepartmentMember))
    assert await visible_ids(db, rahul, "agent") == {p.id: "use"}


async def test_visible_ids_excludes_owned(db):
    priya = await _user(db, "priya@x.io")
    rahul = await _colleague(db, priya, "rahul@x.io")
    mine = await _agent(db, rahul)
    theirs = await _agent(db, priya)
    org_id = await _everyone(db, priya)
    await shares.share(db, priya, "agent", theirs.id, "organisation", org_id)
    await shares.share(db, rahul, "agent", mine.id, "organisation", org_id)
    assert await visible_ids(db, rahul, "agent") == {theirs.id: "use"}
    assert await visible_ids(db, priya, "agent") == {mine.id: "use"}
    assert await visible_ids(db, rahul, "skill") == {}


async def test_collaborator_rule_unchanged(db):
    priya = await _user(db, "priya@x.io")
    helper = await _user(db, "helper@x.io")  # another organisation
    p = await _agent(db, priya)
    db.add(ProjectCollaborator(project_id=p.id, user_id=helper.id, added_by=priya.id))
    await db.flush()
    assert await _allowed(db, helper, p) == {"use", "edit"}
    assert await visible_ids(db, helper, "agent") == {}


async def test_owner_deleted_cascades_shares(db):
    priya = await _user(db, "priya@x.io")
    p = await _agent(db, priya)
    await shares.share(db, priya, "agent", p.id, "organisation", await _everyone(db, priya))
    await db.delete(priya)
    await db.flush()
    assert await db.scalar(select(Share.id)) is None


async def test_admin_removing_a_member_drops_their_shared_access_at_once(kdb, db):
    priya = await _user(db, "priya@x.io")
    rahul = await _colleague(db, priya, "rahul@x.io")
    sales = await service.create_department(db, priya, "Sales")
    await service.set_department_members(db, priya, sales.id, [rahul.id])
    p = await _agent(db, priya)
    await shares.share(db, priya, "agent", p.id, "organisation", await _everyone(db, priya))
    await shares.share(db, priya, "agent", p.id, "department", sales.id)
    assert await _allowed(db, rahul, p) == {"use"}
    await service.remove_member(db, priya, rahul.id)  # Priya is the admin
    assert await _allowed(db, rahul, p) == set()
    assert await visible_ids(db, rahul, "agent") == {}


async def test_department_share_needs_the_department_in_the_viewers_own_org(db):
    """Defence in depth: a department row left behind for someone now in another
    organisation (never written by the service) reaches nothing."""
    priya = await _user(db, "priya@x.io")
    sales = await service.create_department(db, priya, "Sales")
    p = await _agent(db, priya)
    await shares.share(db, priya, "agent", p.id, "department", sales.id)
    outsider = await _user(db, "outsider@x.io")  # their own organisation
    db.add(DepartmentMember(department_id=sales.id, user_id=outsider.id))
    await db.flush()
    assert await _allowed(db, outsider, p) == set()
    assert await visible_ids(db, outsider, "agent") == {}


async def test_a_deleted_thing_reaches_nobody(db):
    """A share names its thing without a foreign key: once the agent or skill is gone, it
    reaches nobody, and deleting a skill deletes its shares."""
    from zerolag.skills import library
    from zerolag.skills.models import Skill

    priya = await _user(db, "priya@x.io")
    rahul = await _colleague(db, priya, "rahul@x.io")
    org_id = await _everyone(db, priya)
    p = await _agent(db, priya)
    skill = Skill(owner_id=priya.id, name="tone", description="d", source="yours")
    db.add(skill)
    await db.flush()
    await shares.share(db, priya, "agent", p.id, "organisation", org_id)
    await shares.share(db, priya, "skill", skill.id, "organisation", org_id)
    assert await visible_ids(db, rahul, "agent") == {p.id: "use"}
    assert await visible_ids(db, rahul, "skill") == {skill.id: "use"}
    await db.execute(delete(Project).where(Project.id == p.id))
    assert await visible_ids(db, rahul, "agent") == {}
    assert not await can(db, rahul, "use", "agent", priya.id, p.id)
    await library.delete(db, priya.id, "tone")
    assert await visible_ids(db, rahul, "skill") == {}
    assert (await db.scalars(select(Share).where(Share.kind == "skill"))).all() == []
