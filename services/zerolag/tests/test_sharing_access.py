from datetime import UTC, datetime

import pytest
import pytest_asyncio
from fastapi import HTTPException

from zerolag.accounts.models import User
from zerolag.builder.models import Project
from zerolag.sharing.access import agent_access, is_employee_project, owner_only_access
from zerolag.sharing.models import ProjectCollaborator


@pytest_asyncio.fixture
async def db(app):
    async with app.state.sessionmaker() as s:
        yield s


async def _user(db, email):
    u = User(email=email, password_hash="x")
    db.add(u)
    await db.flush()
    return u


async def _setup(db, kind="agent", share=True):
    owner = await _user(db, "owner@x.io")
    helper = await _user(db, "helper@x.io")
    p = Project(owner_id=owner.id, kind=kind, title="T", prompt="p")
    db.add(p)
    await db.flush()
    if share:
        db.add(ProjectCollaborator(project_id=p.id, user_id=helper.id, added_by=owner.id))
    await db.commit()
    return owner, helper, p


async def test_owner_gets_owner_role(db):
    owner, _, p = await _setup(db)
    access = await agent_access(p.id, db, owner)
    assert access.role == "owner"
    assert access.scope.owner_id == owner.id
    assert access.project.id == p.id


async def test_collaborator_acts_as_owner(db):
    owner, helper, p = await _setup(db)
    access = await agent_access(p.id, db, helper)
    assert access.role == "collaborator"
    assert access.scope.owner_id == owner.id
    assert access.user.id == helper.id
    assert access.owner.id == owner.id


async def test_stranger_gets_404(db):
    _, helper, p = await _setup(db, share=False)
    with pytest.raises(HTTPException) as e:
        await agent_access(p.id, db, helper)
    assert e.value.status_code == 404
    assert e.value.detail == "Not found"


async def test_assistant_project_is_404(db):
    owner, _, p = await _setup(db, kind="assistant")
    with pytest.raises(HTTPException) as e:
        await agent_access(p.id, db, owner)
    assert e.value.status_code == 404


async def test_disabled_owner_hides_from_collaborator(db):
    owner, helper, p = await _setup(db)
    owner.disabled_at = datetime.now(UTC)
    await db.commit()
    with pytest.raises(HTTPException) as e:
        await agent_access(p.id, db, helper)
    assert e.value.status_code == 404


async def test_owner_only_refuses_collaborator(db):
    owner, helper, p = await _setup(db)
    with pytest.raises(HTTPException) as e:
        await owner_only_access(await agent_access(p.id, db, helper))
    assert e.value.status_code == 403
    assert e.value.detail == "Only the agent's owner can do that."
    ok = await owner_only_access(await agent_access(p.id, db, owner))
    assert ok.role == "owner"


async def test_is_employee_project_false_for_plain_agent(db):
    _, _, p = await _setup(db)
    assert await is_employee_project(db, p.id) is False


async def test_collaborator_row_on_assistant_project_is_404(db):
    _, helper, p = await _setup(db, kind="assistant")
    with pytest.raises(HTTPException) as e:
        await agent_access(p.id, db, helper)
    assert e.value.status_code == 404
