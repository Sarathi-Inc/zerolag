from decimal import Decimal

import pytest
import pytest_asyncio
from sqlalchemy.exc import IntegrityError

from zerolag.accounts.models import User
from zerolag.assistant.models import AssistantThread
from zerolag.builder.models import Project
from zerolag.config import Settings
from zerolag.proxy.tokens import issue_token
from zerolag.sharing.models import ProjectShareSettings


@pytest_asyncio.fixture
async def db(app):
    async with app.state.sessionmaker() as s:
        yield s


async def _setup(db):
    owner = User(email="o@x.io", password_hash="x")
    helper = User(email="h@x.io", password_hash="x")
    db.add_all([owner, helper])
    await db.flush()
    p = Project(owner_id=owner.id, kind="agent", title="T", prompt="p")
    db.add(p)
    await db.flush()
    return owner, helper, p


async def test_one_live_owner_chat_thread(db):
    owner, _, p = await _setup(db)
    db.add(AssistantThread(owner_id=owner.id, agent_id=p.id))
    await db.commit()
    db.add(AssistantThread(owner_id=owner.id, agent_id=p.id))
    with pytest.raises(IntegrityError):
        await db.commit()


async def test_one_live_helper_thread_per_collaborator(db):
    owner, helper, p = await _setup(db)
    db.add(AssistantThread(owner_id=owner.id, agent_id=p.id, helper_user_id=helper.id))
    await db.commit()
    db.add(AssistantThread(owner_id=owner.id, agent_id=p.id, helper_user_id=helper.id))
    with pytest.raises(IntegrityError):
        await db.commit()


async def test_owner_chat_and_helper_thread_coexist(db):
    owner, helper, p = await _setup(db)
    db.add(AssistantThread(owner_id=owner.id, agent_id=p.id))
    db.add(AssistantThread(owner_id=owner.id, agent_id=p.id, helper_user_id=helper.id))
    await db.commit()


async def test_issue_token_stores_actor(db):
    owner, helper, p = await _setup(db)
    _, row = await issue_token(
        db, owner.id, "employee", "t", agent_id=p.id, actor_user_id=helper.id
    )
    assert row.actor_user_id == helper.id
    _, plain = await issue_token(db, owner.id, "employee", "t2", agent_id=p.id)
    assert plain.actor_user_id is None


async def test_share_settings_row(db):
    _, _, p = await _setup(db)
    db.add(ProjectShareSettings(project_id=p.id, helper_allowance_usd=Decimal("2.5")))
    await db.commit()


def test_default_allowance():
    assert Settings.model_fields["helper_allowance_usd"].default == Decimal("5.00")
