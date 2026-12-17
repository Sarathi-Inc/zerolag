"""Level 9 plan 1: chain rules (depth, cycles, count) and the budget a task shares."""

from decimal import Decimal

from test_handoffs_models import _handoff, _world

from zerolag.assistant.models import AssistantJob
from zerolag.builder.models import Project
from zerolag.handoffs import chain


async def _project(db, user, title="X") -> Project:
    p = Project(owner_id=user.id, title=title, prompt="", status="ready")
    db.add(p)
    await db.flush()
    return p


def _child_job(user, root, handoff, spent="0") -> AssistantJob:
    return AssistantJob(
        thread_id=root.thread_id,
        owner_id=user.id,
        agent_id="callee",
        kind="employee",
        model="m",
        max_steps=5,
        max_usd=Decimal(1),
        max_seconds=60,
        input_json="x",
        handoff_id=handoff.id,
        spent_usd=Decimal(spent),
    )


async def test_root_position(app):
    async with app.state.sessionmaker() as db:
        _u, project, _o, _t, job = await _world(db)
        pos = await chain.position_of(db, job)
        assert pos == chain.Position(job.id, 0, (project.id,), False)


async def test_child_position(app):
    async with app.state.sessionmaker() as db:
        user, project, other, _t, job = await _world(db)
        h = _handoff(user, job, other, outside=True)
        db.add(h)
        await db.flush()
        child = _child_job(user, job, h)
        db.add(child)
        await db.flush()
        pos = await chain.position_of(db, child)
        assert pos == chain.Position(job.id, 1, (project.id, other.id), True)


async def test_fourth_level_refused(app):
    async with app.state.sessionmaker() as db:
        _user, _p, other, _t, job = await _world(db)
        pos = chain.Position(job.id, 3, ("a", "b", "c", "d"), False)
        assert await chain.refusal(db, pos, other.id, "Z") == chain.TOO_DEEP
        ok = chain.Position(job.id, 2, ("a", "b", "c"), False)
        assert await chain.refusal(db, ok, other.id, "Z") is None


async def test_cycle_refused(app):
    async with app.state.sessionmaker() as db:
        _user, a, b, _t, job = await _world(db)
        pos = chain.Position(job.id, 1, (a.id, b.id), False)
        assert await chain.refusal(db, pos, a.id, "Alpha") == chain.IN_CHAIN.format(name="Alpha")


async def test_same_agent_other_branch_ok(app):
    async with app.state.sessionmaker() as db:
        user, a, b, _t, job = await _world(db)
        c = await _project(db, user)
        db.add(_handoff(user, job, b))  # A -> B finished on its own branch
        await db.flush()
        pos = chain.Position(job.id, 1, (a.id, c.id), False)  # A -> C
        assert await chain.refusal(db, pos, b.id, "B") is None


async def test_eleventh_refused(app):
    async with app.state.sessionmaker() as db:
        user, a, b, _t, job = await _world(db)
        for _ in range(10):
            db.add(_handoff(user, job, b))
        await db.flush()
        pos = chain.Position(job.id, 0, (a.id,), False)
        assert await chain.refusal(db, pos, b.id, "B") == chain.TOO_MANY


async def test_budget_counts_all_jobs(app):
    async with app.state.sessionmaker() as db:
        user, _p, other, _t, job = await _world(db)
        job.max_usd, job.spent_usd = Decimal("1.00"), Decimal("0.40")
        h = _handoff(user, job, other, callee_kind="employee")
        agent = _handoff(user, job, other, callee_kind="agent", cost_usd=Decimal("0.10"))
        db.add_all([h, agent])
        await db.flush()
        db.add(_child_job(user, job, h, spent="0.30"))
        await db.flush()
        assert await chain.budget_left(db, job.id) == Decimal("0.20")


async def test_budget_floor(app):
    """The root keeps a reserve (the larger of $0.05 and 10% of its budget) to finish with;
    a hand-off needs $0.05 beyond it."""
    async with app.state.sessionmaker() as db:
        _user, a, b, _t, job = await _world(db)
        job.max_usd, job.spent_usd = Decimal("1.00"), Decimal("0.86")  # 0.14 left
        await db.flush()
        pos = chain.Position(job.id, 0, (a.id,), False)
        assert await chain.handoff_budget(db, job.id) == Decimal("0.04")
        assert await chain.refusal(db, pos, b.id, "B") == chain.NO_BUDGET
        job.spent_usd = Decimal("0.85")  # 0.15 left: 0.05 for a hand-off
        await db.flush()
        assert await chain.refusal(db, pos, b.id, "B") is None
        job.spent_usd = Decimal("0.50")
        await db.flush()
        assert await chain.handoff_budget(db, job.id) == Decimal("0.40")
        # A small budget keeps the $0.05 floor as its reserve.
        job.max_usd, job.spent_usd = Decimal("0.20"), Decimal("0.11")  # 0.09 left
        await db.flush()
        assert await chain.handoff_budget(db, job.id) == Decimal("0.04")
        assert await chain.refusal(db, pos, b.id, "B") == chain.NO_BUDGET
