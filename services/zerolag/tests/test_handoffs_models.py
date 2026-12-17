"""Level 9 plan 1: the hand-off and Can ask tables."""

from decimal import Decimal

import pytest
from sqlalchemy.exc import IntegrityError

from zerolag.accounts.models import User
from zerolag.assistant.models import AssistantJob, AssistantThread
from zerolag.builder.models import Project
from zerolag.handoffs.models import CanAsk, Handoff


async def _world(db):
    user = User(email="o@example.com", password_hash="x")
    db.add(user)
    await db.flush()
    project = Project(owner_id=user.id, title="P", prompt="", status="ready")
    other = Project(owner_id=user.id, title="Q", prompt="", status="ready")
    db.add_all([project, other])
    await db.flush()
    thread = AssistantThread(owner_id=user.id)
    db.add(thread)
    await db.flush()
    job = AssistantJob(
        thread_id=thread.id,
        owner_id=user.id,
        agent_id=project.id,
        kind="assistant",
        model="m",
        max_steps=5,
        max_usd=Decimal("1"),
        max_seconds=60,
        input_json="x",
    )
    db.add(job)
    await db.flush()
    return user, project, other, thread, job


def _handoff(user, job, callee, **over) -> Handoff:
    fields = {
        "owner_id": user.id,
        "root_job_id": job.id,
        "caller_job_id": job.id,
        "caller_seq": 1,
        "caller_agent_id": job.agent_id,
        "callee_project_id": callee.id,
        "callee_kind": "agent",
        "depth": 1,
        "chain": [job.agent_id, callee.id],
        "input_json": "x",
    }
    return Handoff(**{**fields, **over})


async def test_handoff_defaults(app):
    async with app.state.sessionmaker() as db:
        user, _p, other, _t, job = await _world(db)
        row = _handoff(user, job, other)
        db.add(row)
        await db.commit()
        await db.refresh(row)
        assert row.status == "queued"
        assert row.cost_usd == 0
        assert row.send_back_of is None
        assert row.outside is False
        assert row.id.startswith("hof_")


async def test_status_check(app):
    async with app.state.sessionmaker() as db:
        user, _p, other, _t, job = await _world(db)
        db.add(_handoff(user, job, other, status="weird"))
        with pytest.raises(IntegrityError):
            await db.flush()


async def test_can_ask_pk_unique(app):
    async with app.state.sessionmaker() as db:
        user, project, other, _t, _j = await _world(db)
        db.add(
            CanAsk(
                employee_project_id=project.id,
                member_project_id=other.id,
                owner_id=user.id,
                position=0,
            )
        )
        await db.flush()
        db.add(
            CanAsk(
                employee_project_id=project.id,
                member_project_id=other.id,
                owner_id=user.id,
                position=1,
            )
        )
        with pytest.raises(IntegrityError):
            await db.flush()


async def test_job_and_thread_columns_default(app):
    async with app.state.sessionmaker() as db:
        _u, _p, _o, thread, job = await _world(db)
        await db.commit()
        await db.refresh(job)
        await db.refresh(thread)
        assert job.handoff_id is None
        assert thread.handoff is False
