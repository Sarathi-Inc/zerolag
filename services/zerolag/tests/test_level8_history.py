"""Level 8 plan 2: deploy history (which version was live when), the version on every
employee job, and the watch tables."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from test_employee_improve import (
    FakeReplays,
    _improve,
    _key,  # noqa: F401  (fixture)
)
from test_employee_improve import _setup as _employee_setup
from test_runtime_deploy import (
    _two_ready_versions,
    agents,  # noqa: F401  (fixture)
    deploy_now,
    login,
    ready_project,
    settle_all,
)
from test_runtime_preview import Upstream

from zerolag.assistant import runtime as jobs
from zerolag.assistant.models import AssistantJob
from zerolag.autonomy import history
from zerolag.autonomy.models import DeployEvent, ReleaseWatch
from zerolag.employees import spec as employee_spec
from zerolag.versions import store as versions_store
from zerolag.versions.models import AgentChange


async def _events(app, pid: str) -> list[DeployEvent]:
    async with app.state.sessionmaker() as s:
        rows = await s.scalars(
            select(DeployEvent).where(DeployEvent.project_id == pid).order_by(DeployEvent.at)
        )
        return list(rows)


async def test_version_at_follows_events(app):
    c, owner = await login(app)
    pid, _b = await ready_project(app, owner)
    t0 = datetime(2026, 12, 1, 10, tzinfo=UTC)
    async with app.state.sessionmaker() as s:
        e1 = await history.record_live(s, pid, owner, 1, None, "owner")
        e1.at = t0
        e2 = await history.record_live(s, pid, owner, 2, None, "agent")
        e2.at = t0 + timedelta(hours=2)
        await s.commit()
        assert await history.version_at(s, pid, t0 + timedelta(hours=1)) == 1
        assert await history.version_at(s, pid, t0 + timedelta(hours=3)) == 2
        assert await history.version_at(s, pid, t0) == 1  # at the event itself
        assert await history.version_at(s, pid, t0 - timedelta(seconds=1)) is None
    await c.aclose()


async def test_deploy_finish_records_a_live_event_once(app, upstream_mock, fake_target, agents):  # noqa: F811
    Upstream(upstream_mock)
    c, owner = await login(app)
    pid, first = await ready_project(app, owner)
    async with app.state.sessionmaker() as s:
        from zerolag.generate.models import Build

        await versions_store.add_version(s, await s.get(Build, first), "plan", app.state.settings)
        await s.commit()
    _r, shown = await deploy_now(app, c, pid)
    assert shown["status"] == "running"
    (e,) = await _events(app, pid)
    assert (e.version_number, e.build_id, e.actor, e.owner_id) == (1, first, "owner", owner)

    # a key rotation redeploys the same version: no new event
    _r, shown = await deploy_now(app, c, pid, {"rotateKey": True})
    assert shown["status"] == "running"
    assert len(await _events(app, pid)) == 1


async def test_deploy_then_revert_records_each_move(app, upstream_mock, fake_target, agents):  # noqa: F811
    Upstream(upstream_mock)
    c, owner = await login(app)
    pid, first = await ready_project(app, owner)
    async with app.state.sessionmaker() as s:
        from zerolag.generate.models import Build

        await versions_store.add_version(s, await s.get(Build, first), "plan", app.state.settings)
        await s.commit()
    await deploy_now(app, c, pid)
    # a second version, deployed; then a revert to v1
    async with app.state.sessionmaker() as s:
        from zerolag.generate.models import Build, BuildFile

        b1 = await s.get(Build, first)
        b2 = Build(project_id=pid, owner_id=owner, prd_version=1, status="ready")
        s.add(b2)
        await s.flush()
        files = await s.scalars(select(BuildFile).where(BuildFile.build_id == b1.id))
        s.add_all(BuildFile(build_id=b2.id, path=f.path, content=f.content) for f in files)
        await versions_store.add_version(s, b2, "plan", app.state.settings)
        await s.commit()
    await deploy_now(app, c, pid)
    r = await c.post(f"/api/projects/{pid}/changes/revert", json={"version": 1})
    assert r.status_code == 200, r.text
    await settle_all(app)
    assert [e.version_number for e in await _events(app, pid)] == [1, 2, 1]
    assert {e.actor for e in await _events(app, pid)} == {"owner"}
    await c.aclose()


async def test_employee_job_carries_its_version(app, monkeypatch):
    fake = FakeReplays({"a": True, "b": False}, {"a": True, "b": True})
    c, oid, employee, _stages = await _employee_setup(app, monkeypatch, fake)
    pid = employee.project_id
    assert [e.version_number for e in await _events(app, pid)] == [1]  # on activation

    body = await _improve(c, pid)
    r = await c.post(f"/api/projects/{pid}/improvements/{body['id']}/approve", json={})
    assert r.status_code == 200, r.text
    assert [e.version_number for e in await _events(app, pid)] == [1, 2]

    async with app.state.sessionmaker() as s:
        job = AssistantJob(
            thread_id=employee.chat_thread_id,
            owner_id=oid,
            agent_id=pid,
            kind=employee_spec.KIND,
            model="m",
            max_steps=1,
            max_usd=Decimal(1),
            max_seconds=60,
            input_json="x",
        )
        s.add(job)
        await s.commit()
        job_id = job.id
    ctx = jobs.JobContext(app, job_id, oid, employee.chat_thread_id, pid, employee_spec.KIND)
    await employee_spec.build(ctx)
    async with app.state.sessionmaker() as s:
        assert (await s.get(AssistantJob, job_id)).version_number == 2

    # the owner reverts: a live event for v1, and the next job runs v1
    r = await c.post(f"/api/projects/{pid}/changes/revert", json={"version": 1})
    assert r.status_code == 200, r.text
    assert [e.version_number for e in await _events(app, pid)] == [1, 2, 1]
    await employee_spec.build(ctx)
    async with app.state.sessionmaker() as s:
        assert (await s.get(AssistantJob, job_id)).version_number == 1


async def test_change_actor_defaults_to_owner(app):
    c, owner = await login(app)
    pid, _b = await ready_project(app, owner)
    async with app.state.sessionmaker() as s:
        a = await versions_store.record_change(s, pid, owner, "revert", "Reverted to v1.", 1)
        b = await versions_store.record_change(
            s, pid, owner, "revert", "Rolled back to v1.", 1, actor="agent", reason="worse"
        )
        await s.commit()
        a = await s.get(AgentChange, a.id)
        b = await s.get(AgentChange, b.id)
        assert (a.actor, a.reason) == ("owner", None)
        assert (b.actor, b.reason) == ("agent", "worse")
    await c.aclose()


async def test_one_open_watch_per_project(app):
    c, owner = await login(app)
    pid, _b = await ready_project(app, owner)

    def watch(stage: str = "watching") -> ReleaseWatch:
        return ReleaseWatch(
            project_id=pid, owner_id=owner, version_number=2, previous_number=1,
            kind="rules", stage=stage,
        )  # fmt: skip

    async with app.state.sessionmaker() as s:
        s.add(watch("closed"))
        s.add(watch("closed"))  # closed ones don't count
        s.add(watch())
        await s.commit()
    async with app.state.sessionmaker() as s:
        s.add(watch("shadow"))
        with pytest.raises(IntegrityError):
            await s.commit()
    await c.aclose()


async def test_two_ready_versions_helper_still_works(app):
    """`_two_ready_versions` (used by deploy tests) makes versions without deploying: no
    live event is written for a version that was never deployed."""
    c, owner = await login(app)
    pid, first = await ready_project(app, owner)
    await _two_ready_versions(app, owner, pid, first)
    assert await _events(app, pid) == []
    await c.aclose()
