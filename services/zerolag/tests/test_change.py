from datetime import UTC, datetime
from uuid import uuid4

import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr

from zerolag.accounts.models import User
from zerolag.assistant.runtime import seal
from zerolag.builder.change import (
    change_view,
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


async def test_plan_data_reads_the_current_builds_plan_when_a_newer_one_failed(app):
    async with app.state.sessionmaker() as s:
        p, o = await _project(s)
        _prd(s, p, o, 1, {"tools": []}, True)
        _prd(s, p, o, 2, {"tools": ["web_search"]}, True)
        b1 = await _build(s, p, o, n=1)
        await _build(s, p, o, "build_failed", n=2)
        v1 = AgentVersion(
            project_id=p.id, owner_id=o, number=1, build_id=b1.id, kind="plan", summary="s"
        )
        s.add(v1)
        await s.flush()
        p.current_version_id = v1.id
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


@pytest.fixture(autouse=True)
def _key(app):
    app.state.settings = app.state.settings.model_copy(
        update={"zerolag_secret_key": SecretStr(Fernet.generate_key().decode())}
    )


async def _view(app, s, p):
    await s.refresh(p)
    return await change_view(s, p, app.state.settings)


async def _built(s, p, o, n=2, kind="plan", **version):
    """Builds 1..n with versions 1..n; the latest is current. Returns the builds."""
    builds = []
    for i in range(1, n + 1):
        b = await _build(s, p, o, n=i)
        builds.append(b)
        v = AgentVersion(
            project_id=p.id,
            owner_id=o,
            number=i,
            build_id=b.id,
            kind=kind,
            summary="s",
            **(version if i == n else {}),
        )
        s.add(v)
        await s.flush()
        p.current_version_id = v.id
    return builds


async def test_change_view_none_before_the_first_build(app):
    async with app.state.sessionmaker() as s:
        p, _o = await _project(s, "conversing")
        await s.commit()
        assert await _view(app, s, p) is None


async def test_change_view_waiting(app):
    async with app.state.sessionmaker() as s:
        p, o = await _project(s)
        await _built(s, p, o, n=1)
        _prd(s, p, o, 1, {"tools": []}, True)
        _prd(s, p, o, 2, {"tools": []}, False)
        await s.commit()
        v = await _view(app, s, p)
        assert v["phase"] == "waiting"
        assert v["version"] is None and v["warnings"] == [] and v["error"] is None
        assert v["checked"] is False and v["deployed"] is False


async def test_change_view_building(app):
    async with app.state.sessionmaker() as s:
        p, o = await _project(s)
        await _built(s, p, o, n=1)
        await _build(s, p, o, status="building", n=2)
        await s.commit()
        assert (await _view(app, s, p))["phase"] == "building"


async def test_change_view_failed_shows_the_error(app):
    async with app.state.sessionmaker() as s:
        p, o = await _project(s)
        await _built(s, p, o, n=1)
        b = await _build(s, p, o, status="build_failed", n=2)
        b.error = "The tests did not pass."
        await s.commit()
        v = await _view(app, s, p)
        assert (v["phase"], v["error"]) == ("failed", "The tests did not pass.")


async def test_change_view_an_old_failed_build_is_not_a_failed_change(app):
    async with app.state.sessionmaker() as s:
        p, o = await _project(s)
        await _build(s, p, o, status="build_failed", n=1)
        await _built(s, p, o, n=2)
        await s.commit()
        assert (await _view(app, s, p))["phase"] != "failed"


async def test_change_view_checking(app):
    app.state.settings = app.state.settings.model_copy(update={"rebuild_check_on_build": True})
    async with app.state.sessionmaker() as s:
        p, o = await _project(s)
        await _built(s, p, o, check_status="pending")
        await s.commit()
        v = await _view(app, s, p)
        assert (v["phase"], v["version"], v["checked"]) == ("checking", 2, False)


async def test_change_view_a_pending_check_is_stable_when_checks_are_off(app):
    assert app.state.settings.rebuild_check_on_build is False  # the tests' default
    async with app.state.sessionmaker() as s:
        p, o = await _project(s)
        await _built(s, p, o, check_status="pending")
        await s.commit()
        v = await _view(app, s, p)
        assert (v["phase"], v["version"], v["checked"]) == ("stable", 2, False)


async def test_change_view_offers_no_deploy_unless_the_agent_is_ready(app):
    async with app.state.sessionmaker() as s:
        p, o = await _project(s, "build_failed")
        await _built(s, p, o)
        await s.commit()
        assert await _view(app, s, p) is None
        p.status = "ready"
        await s.commit()
        assert (await _view(app, s, p))["phase"] == "stable"


async def test_change_view_unstable_lists_warnings(app):
    async with app.state.sessionmaker() as s:
        p, o = await _project(s)
        sealed = seal({"warnings": ["core", "quality"], "scorecard": {}}, app.state.settings)
        await _built(s, p, o, check_status="done", check_ciphertext=sealed)
        await s.commit()
        v = await _view(app, s, p)
        assert (v["phase"], v["warnings"], v["checked"]) == ("unstable", ["core", "quality"], True)


async def test_change_view_stable_checked(app):
    async with app.state.sessionmaker() as s:
        p, o = await _project(s)
        sealed = seal({"warnings": [], "scorecard": {}}, app.state.settings)
        await _built(s, p, o, check_status="done", check_ciphertext=sealed)
        await s.commit()
        v = await _view(app, s, p)
        assert (v["phase"], v["checked"], v["warnings"]) == ("stable", True, [])


async def test_change_view_stable_unchecked_when_the_check_failed(app):
    async with app.state.sessionmaker() as s:
        p, o = await _project(s)
        await _built(s, p, o, check_status="failed")
        await s.commit()
        v = await _view(app, s, p)
        assert (v["phase"], v["checked"]) == ("stable", False)


async def test_change_view_stable_unchecked_when_there_was_no_check(app):
    async with app.state.sessionmaker() as s:
        p, o = await _project(s)
        await _built(s, p, o)
        await s.commit()
        v = await _view(app, s, p)
        assert (v["phase"], v["checked"]) == ("stable", False)


async def test_change_view_none_once_deployed(app):
    async with app.state.sessionmaker() as s:
        p = await _two_builds_pinned(s, 2)
        assert await _view(app, s, p) is None


async def test_change_view_none_for_the_first_version(app):
    async with app.state.sessionmaker() as s:
        p, o = await _project(s)
        await _built(s, p, o, n=1)
        await s.commit()
        assert await _view(app, s, p) is None


async def test_change_view_deployed_flag(app):
    async with app.state.sessionmaker() as s:
        p = await _two_builds_pinned(s, 1)
        v = await _view(app, s, p)
        assert v["deployed"] is True and v["phase"] == "stable"


async def test_the_draft_payload_has_change(app):
    from test_generate_build import _login

    c, owner = await _login(app)
    async with app.state.sessionmaker() as s:
        p = Project(owner_id=owner, title="T", prompt="p", status="ready")
        s.add(p)
        await s.flush()
        await _built(s, p, owner)
        await s.commit()
        pid = p.id
    r = await c.get(f"/api/projects/{pid}")
    assert r.status_code == 200
    assert r.json()["change"]["phase"] == "stable"


async def test_the_draft_payload_says_if_it_has_a_ready_build(app):
    from zerolag.builder.routes import _draft

    async with app.state.sessionmaker() as s:
        p, o = await _project(s)
        await s.commit()
        assert (await _draft(s, p, app.state.settings))["hasReadyBuild"] is False
        await _build(s, p, o)
        await s.commit()
        assert (await _draft(s, p, app.state.settings))["hasReadyBuild"] is True


async def test_a_collaborator_sees_no_owner_spending_refusal_in_a_failed_change(app, kdb):
    from zerolag.builder.routes import _draft
    from zerolag.proxy.limits import OWNER_LIMIT_MESSAGE

    refusal = (
        "Deployed agents have used their share of today's limit ($0.50). It renews at 00:00 "
        "UTC on 16 Dec (in 3 h 12 m). To raise it, contact admin@example.com."
    )

    async with app.state.sessionmaker() as s:
        p, o = await _project(s)
        await _built(s, p, o, n=1)
        b = await _build(s, p, o, status="build_failed", n=2)
        b.error = f"The model call failed (429): {refusal}"
        await s.commit()
        owner = (await _draft(s, p, app.state.settings))["change"]
        assert owner["error"] == b.error
        helper = (await _draft(s, p, app.state.settings, collaborator=True))["change"]
        assert helper["error"] == f"The model call failed (429): {OWNER_LIMIT_MESSAGE}"
