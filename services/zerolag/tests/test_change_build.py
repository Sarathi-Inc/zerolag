"""Approving a change to a built agent builds it beside the live version."""

import copy

from sqlalchemy import select
from test_generate_build import (
    CASES,
    GOOD_PROMPT,
    PRD,
    WEAK_PROMPT,
    Upstream,
    _build,
    _login,
    _msg,
    _project,
    _status,
    done,
    settle,
    write,
)

from zerolag.builder.models import PrdVersion, Project
from zerolag.builder.prd import PrdView
from zerolag.generate.models import Build
from zerolag.runtime.models import AgentRuntime
from zerolag.versions import store
from zerolag.versions.models import AgentVersion


async def _built_agent(app, upstream_mock):
    """A chat agent built from plan version 1 (a real build), and its upstream script."""
    up = Upstream(
        upstream_mock,
        _msg([write("prompt.md", GOOD_PROMPT), write("tests/cases.yaml", CASES)]),
        _msg([done()]),
    )
    c, owner = await _login(app)
    pid = await _project(app, owner)
    assert (await c.post(f"/api/projects/{pid}/approve", json={})).status_code == 200
    await settle()
    assert await _status(app, pid) == "ready"
    return up, c, owner, pid


async def _add_draft(app, pid: str, owner: str, version: int = 2, **over) -> None:
    data = PrdView.model_validate(
        {**copy.deepcopy(PRD), "tone": "Formal", "version": version, **over}
    ).model_dump(by_alias=True, mode="json")
    async with app.state.sessionmaker() as s:
        s.add(PrdVersion(project_id=pid, owner_id=owner, version=version, data=data))
        await s.commit()


async def _current_build_id(app, pid: str) -> str | None:
    async with app.state.sessionmaker() as s:
        b = await store.current_build(s, pid)
        return b.id if b else None


async def test_approving_a_change_builds_it_and_the_agent_stays_ready(app, upstream_mock):
    up, c, owner, pid = await _built_agent(app, upstream_mock)
    await _add_draft(app, pid, owner)
    up.builder.extend(
        [_msg([write("prompt.md", GOOD_PROMPT), write("tests/cases.yaml", CASES), done()])]
    )
    async with app.state.sessionmaker() as s:
        title = (await s.get(Project, pid)).title

    r = await c.post(f"/api/projects/{pid}/approve", json={})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "ready"
    assert (await _build(app, pid)).status == "building"
    assert await _status(app, pid) == "ready"
    async with app.state.sessionmaker() as s:
        v2 = await s.scalar(
            select(PrdVersion).where(PrdVersion.project_id == pid, PrdVersion.version == 2)
        )
        assert v2.approved_at is not None
        assert (await s.get(Project, pid)).title == title
    await settle()
    await c.aclose()


async def test_preview_and_deploy_use_the_old_build_while_the_change_builds(app, upstream_mock):
    up, c, owner, pid = await _built_agent(app, upstream_mock)
    old = await _current_build_id(app, pid)
    await _add_draft(app, pid, owner)
    up.builder.extend(
        [_msg([write("prompt.md", GOOD_PROMPT), write("tests/cases.yaml", CASES), done()])]
    )
    await c.post(f"/api/projects/{pid}/approve", json={})
    assert (await _build(app, pid)).status == "building"
    assert await _current_build_id(app, pid) == old
    assert await _status(app, pid) == "ready"  # preview and deploy check this, not the build
    r = await c.post(f"/api/projects/{pid}/deploy", json={})
    assert r.status_code != 409, r.text
    await settle()
    await c.aclose()


async def test_a_finished_change_becomes_the_current_version(app, upstream_mock):
    up, c, owner, pid = await _built_agent(app, upstream_mock)
    old = await _current_build_id(app, pid)
    async with app.state.sessionmaker() as s:
        rt = await s.scalar(select(AgentRuntime).where(AgentRuntime.project_id == pid))
        if rt is None:
            rt = AgentRuntime(project_id=pid, owner_id=owner)
            s.add(rt)
        rt.deployed_build_id = old
        await s.commit()
    await _add_draft(app, pid, owner)
    up.builder.extend(
        [_msg([write("prompt.md", GOOD_PROMPT), write("tests/cases.yaml", CASES), done()])]
    )
    await c.post(f"/api/projects/{pid}/approve", json={})
    await settle()

    new = await _build(app, pid)
    assert new.status == "ready" and new.prd_version == 2
    assert await _current_build_id(app, pid) == new.id != old
    async with app.state.sessionmaker() as s:
        v = await store.current_version(s, pid)
        assert (v.number, v.kind) == (2, "plan")
        rt = await s.scalar(select(AgentRuntime).where(AgentRuntime.project_id == pid))
        assert rt.deployed_build_id == old
    assert await _status(app, pid) == "ready"
    await c.aclose()


async def test_a_failed_change_build_leaves_the_agent_ready_on_its_old_version(app, upstream_mock):
    up, c, owner, pid = await _built_agent(app, upstream_mock)
    old = await _current_build_id(app, pid)
    await _add_draft(app, pid, owner)
    up.builder.extend(
        [_msg([write("prompt.md", WEAK_PROMPT), write("tests/cases.yaml", CASES)])]
        + [_msg([done()]) for _ in range(4)]
    )
    await c.post(f"/api/projects/{pid}/approve", json={})
    await settle()

    assert (await _build(app, pid)).status == "build_failed"
    assert await _status(app, pid) == "ready"
    assert await _current_build_id(app, pid) == old
    async with app.state.sessionmaker() as s:
        assert (await store.current_version(s, pid)).number == 1
        versions = (
            await s.scalars(select(AgentVersion).where(AgentVersion.project_id == pid))
        ).all()
        assert len(versions) == 1
    await c.aclose()


async def test_rebuild_uses_the_current_versions_plan(app, upstream_mock):
    up, c, owner, pid = await _built_agent(app, upstream_mock)
    await _add_draft(app, pid, owner)
    up.builder.extend(
        [_msg([write("prompt.md", WEAK_PROMPT), write("tests/cases.yaml", CASES)])]
        + [_msg([done()]) for _ in range(4)]
    )
    await c.post(f"/api/projects/{pid}/approve", json={})
    await settle()
    assert (await _build(app, pid)).prd_version == 2  # v2 is approved, its build failed

    up.builder.extend(
        [_msg([write("prompt.md", GOOD_PROMPT), write("tests/cases.yaml", CASES), done()])]
    )
    r = await c.post(f"/api/projects/{pid}/rebuild", json={})
    assert r.status_code == 200, r.text
    assert (await _build(app, pid)).prd_version == 1
    await settle()
    await c.aclose()


async def test_rebuild_is_not_blocked_by_a_waiting_draft(app, upstream_mock):
    up, c, owner, pid = await _built_agent(app, upstream_mock)
    await _add_draft(app, pid, owner)  # unapproved
    up.builder.extend(
        [_msg([write("prompt.md", GOOD_PROMPT), write("tests/cases.yaml", CASES), done()])]
    )
    r = await c.post(f"/api/projects/{pid}/rebuild", json={})
    assert r.status_code == 200, r.text
    assert (await _build(app, pid)).prd_version == 1
    await settle()
    async with app.state.sessionmaker() as s:
        v2 = await s.scalar(
            select(PrdVersion).where(PrdVersion.project_id == pid, PrdVersion.version == 2)
        )
        assert v2.approved_at is None
    await c.aclose()


async def test_approve_on_a_built_agent_without_a_waiting_change_is_refused(app, upstream_mock):
    _up, c, _owner, pid = await _built_agent(app, upstream_mock)
    r = await c.post(f"/api/projects/{pid}/approve", json={})
    assert r.status_code == 409
    assert r.json() == {"detail": "This plan is already approved."}
    await c.aclose()


async def test_a_build_failed_agent_with_a_waiting_change_can_approve_it(app, upstream_mock):
    up, c, owner, pid = await _built_agent(app, upstream_mock)
    async with app.state.sessionmaker() as s:
        (await s.get(Project, pid)).status = "build_failed"
        await s.commit()
    await _add_draft(app, pid, owner)
    up.builder.extend(
        [_msg([write("prompt.md", GOOD_PROMPT), write("tests/cases.yaml", CASES), done()])]
    )
    r = await c.post(f"/api/projects/{pid}/approve", json={})
    assert r.status_code == 200, r.text
    assert (await _build(app, pid)).prd_version == 2
    assert await _status(app, pid) == "build_failed"
    await settle()
    async with app.state.sessionmaker() as s:
        b = await s.scalar(select(Build).where(Build.project_id == pid, Build.prd_version == 2))
        assert b.status == "ready"
    assert await _status(app, pid) == "ready"
    await c.aclose()


async def test_a_collaborator_approves_a_change_but_only_the_owner_deploys_it(
    app, kdb, upstream_mock
):
    from test_sharing_routes import _join

    from zerolag.versions.models import AgentChange

    up, c, owner, pid = await _built_agent(app, upstream_mock)
    helper, _hid = await _join(app, c, pid)
    await _add_draft(app, pid, owner)
    up.builder.extend(
        [_msg([write("prompt.md", GOOD_PROMPT), write("tests/cases.yaml", CASES), done()])]
    )
    r = await helper.post(f"/api/projects/{pid}/approve", json={})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "ready" and body["access"]["role"] == "collaborator"
    assert body["change"]["phase"] == "building" and body["hasReadyBuild"] is True
    await settle()
    async with app.state.sessionmaker() as s:
        actors = (
            await s.scalars(
                select(AgentChange.actor).where(
                    AgentChange.project_id == pid, AgentChange.version_number == 2
                )
            )
        ).all()
    assert actors and set(actors) == {"collaborator"}
    r = await helper.post(f"/api/projects/{pid}/deploy", json={})
    assert r.status_code == 403
    await helper.aclose()
    await c.aclose()
