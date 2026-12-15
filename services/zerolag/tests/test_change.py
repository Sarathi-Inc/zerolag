from datetime import UTC, datetime
from uuid import uuid4

from zerolag.accounts.models import User
from zerolag.builder.change import (
    has_ready_build,
    held_for_deploy,
    is_built_agent,
    latest_approved,
    waiting_change,
)
from zerolag.builder.models import PrdVersion, Project
from zerolag.builder.routes import _retitle
from zerolag.employees.models import Employee
from zerolag.generate.models import Build
from zerolag.runtime.models import AgentRuntime
from zerolag.versions.cases import plan_data, plan_tools
from zerolag.versions.models import AgentVersion


async def _project(s, status="ready"):
    u = User(email=f"{uuid4().hex}@x.com", password_hash="x")
    s.add(u)
    await s.flush()
    p = Project(owner_id=u.id, title="Old", prompt="p", status=status)
    s.add(p)
    await s.flush()
    return p, u.id


async def _build(s, p, owner, status="ready", n=1):
    b = Build(project_id=p.id, owner_id=owner, prd_version=n, status=status)
    s.add(b)
    await s.flush()
    return b


def _prd(s, p, owner, n, data, approved):
    s.add(
        PrdVersion(
            project_id=p.id,
            owner_id=owner,
            version=n,
            data=data,
            approved_at=datetime.now(UTC) if approved else None,
        )
    )


async def test_a_project_with_a_ready_build_is_a_built_agent(app):
    async with app.state.sessionmaker() as s:
        p, o = await _project(s)
        await _build(s, p, o)
        await s.commit()
        assert await has_ready_build(s, p.id)
        assert await is_built_agent(s, p)


async def test_a_project_with_only_failed_builds_is_not(app):
    async with app.state.sessionmaker() as s:
        p, o = await _project(s, "build_failed")
        await _build(s, p, o, "build_failed")
        await s.commit()
        assert not await is_built_agent(s, p)


async def test_an_employee_is_not_a_built_agent(app):
    async with app.state.sessionmaker() as s:
        p, o = await _project(s)
        await _build(s, p, o)
        s.add(Employee(project_id=p.id, owner_id=o, prd_version=1))
        await s.commit()
        assert not await is_built_agent(s, p)


async def test_waiting_change_is_the_unapproved_latest_after_an_approved_one(app):
    async with app.state.sessionmaker() as s:
        p, o = await _project(s)
        _prd(s, p, o, 1, {}, True)
        _prd(s, p, o, 2, {}, False)
        await s.commit()
        assert (await waiting_change(s, p.id)).version == 2
        assert (await latest_approved(s, p.id)).version == 1


async def test_a_first_unapproved_plan_is_not_a_waiting_change(app):
    async with app.state.sessionmaker() as s:
        p, o = await _project(s, "conversing")
        _prd(s, p, o, 1, {}, False)
        await s.commit()
        assert await waiting_change(s, p.id) is None


async def test_plan_data_reads_the_approved_plan_while_a_change_waits(app):
    async with app.state.sessionmaker() as s:
        p, o = await _project(s)
        _prd(s, p, o, 1, {"tools": []}, True)
        _prd(s, p, o, 2, {"tools": ["web_search"]}, False)
        await s.commit()
        assert plan_tools(await plan_data(s, p.id)) == []


async def _two_builds_pinned(s, deployed):
    p, o = await _project(s)
    b1 = await _build(s, p, o, n=1)
    b2 = await _build(s, p, o, n=2)
    s.add(
        AgentVersion(
            project_id=p.id, owner_id=o, number=1, build_id=b1.id, kind="plan", summary="s"
        )
    )
    v2 = AgentVersion(
        project_id=p.id, owner_id=o, number=2, build_id=b2.id, kind="plan", summary="s"
    )
    s.add(v2)
    await s.flush()
    p.current_version_id = v2.id
    if deployed is not None:
        s.add(
            AgentRuntime(
                project_id=p.id,
                owner_id=o,
                deployed_status="running",
                deployed_build_id=(b1 if deployed == 1 else b2).id,
            )
        )
    await s.commit()
    return p


async def test_held_when_the_deployment_runs_an_older_build(app):
    async with app.state.sessionmaker() as s:
        p = await _two_builds_pinned(s, 1)
        assert await held_for_deploy(s, p.id)


async def test_not_held_when_never_deployed(app):
    async with app.state.sessionmaker() as s:
        p = await _two_builds_pinned(s, None)
        assert not await held_for_deploy(s, p.id)


async def test_not_held_when_the_deployment_runs_the_current_build(app):
    async with app.state.sessionmaker() as s:
        p = await _two_builds_pinned(s, 2)
        assert not await held_for_deploy(s, p.id)


async def test_retitle_keeps_a_built_agents_title(app):
    async with app.state.sessionmaker() as s:
        p, o = await _project(s)
        _prd(s, p, o, 1, {"name": "New name"}, True)
        await _build(s, p, o)
        await s.commit()
        await _retitle(s, p)
        assert p.title == "Old"
        q, o2 = await _project(s, "conversing")
        _prd(s, q, o2, 1, {"name": "Fresh"}, False)
        await s.commit()
        await _retitle(s, q)
        assert q.title == "Fresh"
