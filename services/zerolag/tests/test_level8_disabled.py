"""Admin page, Task 5: self-improvement skips disabled accounts and doesn't count spending
refusals as the agent's failures."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import select, update
from test_employees import _employee, _owner
from test_level8_collect import NOW, T0, _agent, _raw, fleet  # noqa: F401

from zerolag.accounts.models import User
from zerolag.assistant.models import AssistantJob
from zerolag.autonomy import collect, shadow, watch, watcher
from zerolag.autonomy.models import AgentAutonomy, AgentRun
from zerolag.runtime import activity

DAILY = "You've reached your daily spending limit of $5.00. It renews at 09:00 UTC."
STUDIO = DAILY + " Ask admin@example.com to raise it."


async def _job(app, employee, oid, pid, error, status="error") -> AssistantJob:
    async with app.state.sessionmaker() as s:
        job = AssistantJob(
            thread_id=employee.chat_thread_id,
            owner_id=oid,
            agent_id=pid,
            kind="employee",
            model="m",
            max_steps=5,
            max_usd=Decimal(1),
            max_seconds=60,
            input_json="x",
            status=status,
            error=error,
            created_at=T0,
            ended_at=T0 + timedelta(minutes=1),
        )
        s.add(job)
        await s.commit()
        return job


async def test_disabled_owner_not_watched(app):
    oid = await _owner(app)
    employee = await _employee(app, oid)
    pid = employee.project_id
    async with app.state.sessionmaker() as s:
        row = await s.get(AgentAutonomy, pid)
        if row is None:
            s.add(AgentAutonomy(project_id=pid, owner_id=oid, mode="suggest"))
        else:
            row.mode = "suggest"
        await s.commit()
    on, _pending = await watcher._projects(app)
    assert pid in on
    async with app.state.sessionmaker() as s:
        await s.execute(update(User).where(User.id == oid).values(disabled_at=datetime.now(UTC)))
        await s.commit()
    on, pending = await watcher._projects(app)
    assert pid not in on and pid not in pending


async def test_limit_refused_job_not_a_failure(app):
    oid = await _owner(app)
    employee = await _employee(app, oid)
    pid = employee.project_id
    await _job(app, employee, oid, pid, STUDIO)
    assert await collect.collect(app, pid, NOW) == 1
    async with app.state.sessionmaker() as s:
        assert (await collect.window_stats(s, pid, 1, None, None)).failed == 0
        row = await s.scalar(select(AgentRun).where(AgentRun.project_id == pid))
        assert row.failed is False


async def test_other_job_error_still_a_failure(app):
    oid = await _owner(app)
    employee = await _employee(app, oid)
    pid = employee.project_id
    await _job(app, employee, oid, pid, "The tool crashed.")
    await collect.collect(app, pid, NOW)
    async with app.state.sessionmaker() as s:
        assert (await s.scalar(select(AgentRun).where(AgentRun.project_id == pid))).failed


async def test_limit_refused_agent_run_not_a_failure(app, fleet):  # noqa: F811
    pid, _oid, agent = await _agent(app, fleet)
    refused = _raw(1, status="failed")
    refused["error"] = DAILY
    broken = _raw(2, status="failed")
    broken["error"] = "boom"
    agent.runs = [refused, broken]
    await collect.collect(app, pid, NOW)
    async with app.state.sessionmaker() as s:
        rows = {r.run_id: r.failed for r in await s.scalars(select(AgentRun))}
    assert rows == {"run_1": False, "run_2": True}


async def test_limit_refusal_not_copied_into_feedback(app, monkeypatch):
    oid = await _owner(app)
    employee = await _employee(app, oid)
    pid = employee.project_id
    refused = await _job(app, employee, oid, pid, STUDIO)
    broken = await _job(app, employee, oid, pid, "The tool crashed.")
    assert (await watch._job_text(app, pid, oid, refused.id))["output"] is None
    assert (await watch._job_text(app, pid, oid, broken.id))["output"] == "The tool crashed."

    async def read(app, src, path, params=None):
        error = DAILY if path.endswith("run_a") else "boom"
        return 200, {
            **_raw(1, status="failed"),
            "id": path.rsplit("/", 1)[1],
            "output": None,
            "error": error,
        }

    monkeypatch.setattr(activity, "_read", read)
    src = activity._Source("deployed", pid, "secret-key-9z", ["secret-key-9z"])
    assert (await watch._agent_run_text(app, src, "run_a"))["output"] is None
    assert (await watch._agent_run_text(app, src, "run_b"))["output"] == "boom"


async def test_canary_job_refused_by_limit_is_not_bad(app):
    oid = await _owner(app)
    employee = await _employee(app, oid)
    pid = employee.project_id
    refused = await _job(app, employee, oid, pid, STUDIO)
    broken = await _job(app, employee, oid, pid, "The tool crashed.")
    async with app.state.sessionmaker() as s:
        assert not await shadow._bad(s, await s.get(AssistantJob, refused.id))
        assert await shadow._bad(s, await s.get(AssistantJob, broken.id))
