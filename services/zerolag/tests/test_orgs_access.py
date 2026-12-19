"""The one access check: the owner may do anything; a collaborator may use and edit a shared
agent, never manage it; a stranger and a colleague in the same organisation get nothing."""

import pytest_asyncio

from zerolag.accounts.models import User
from zerolag.builder.models import Project
from zerolag.orgs import service
from zerolag.orgs.access import can
from zerolag.sharing.models import ProjectCollaborator

ACTIONS = ("use", "edit", "manage")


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


async def _agent(db, owner: User) -> Project:
    p = Project(owner_id=owner.id, kind="agent", title="T", prompt="p")
    db.add(p)
    await db.flush()
    return p


async def _allowed(db, user: User, p: Project) -> set[str]:
    return {a for a in ACTIONS if await can(db, user, a, "agent", p.owner_id, p.id)}


async def test_can_owner(db):
    owner = await _user(db, "owner@x.io")
    p = await _agent(db, owner)
    assert await _allowed(db, owner, p) == set(ACTIONS)


async def test_can_collaborator_use_and_edit_not_manage(db):
    owner = await _user(db, "owner@x.io")
    helper = await _user(db, "helper@x.io")  # another organisation: collaborators still work
    p = await _agent(db, owner)
    db.add(ProjectCollaborator(project_id=p.id, user_id=helper.id, added_by=owner.id))
    await db.flush()
    assert await _allowed(db, helper, p) == {"use", "edit"}
    # a collaborator row is about agents only
    for a in ACTIONS:
        assert not await can(db, helper, a, "knowledge_base", owner.id, p.id)


async def test_can_stranger_false(db):
    owner = await _user(db, "owner@x.io")
    stranger = await _user(db, "stranger@x.io")
    p = await _agent(db, owner)
    assert await _allowed(db, stranger, p) == set()


async def test_can_colleague_false(db):
    owner = await _user(db, "owner@x.io")
    colleague = await _user(db, "colleague@x.io")
    inv = await service.invite(db, owner, "colleague@x.io", "member")
    await service.accept(db, colleague, inv.id)
    assert (await service.membership(db, colleague.id)).org_id == (
        await service.membership(db, owner.id)
    ).org_id
    p = await _agent(db, owner)
    assert await _allowed(db, colleague, p) == set()
    # an admin of the same organisation doesn't reach it either
    await service.set_role(db, owner, colleague.id, "admin")
    assert await _allowed(db, colleague, p) == set()
