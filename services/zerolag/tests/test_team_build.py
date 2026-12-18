"""Level 9 plan 2, Task 4: one approval of a lead's team plan builds the team. New chat and io
members build one after another, new employees activate, and the lead activates last with its
Can ask list set to every member. A failed member stops the team build; retry resumes."""

import asyncio
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from test_builder_employees import employee_prd
from test_builder_loop import Script, _msg, _turn
from test_builder_loop import text as say
from test_generate_build import _login, settle
from test_handoffs_members import _agent
from test_team_builder_tools import _io, _new, _reuse, _team

from zerolag.builder.loop import ERROR_MESSAGE
from zerolag.builder.models import PrdVersion, Project
from zerolag.builder.tools import dispatch
from zerolag.employees.models import Employee
from zerolag.generate import build as build_mod
from zerolag.generate.models import Build
from zerolag.handoffs.members import members_for, name_of
from zerolag.sharing.models import ProjectCollaborator
from zerolag.teams import (
    MEMBER_NOT_FOUND,
    NEEDS_DEPLOY,
    TASK_MEMBER,
    TEAM_BUILD_FAILED,
    TEAM_READY,
)
from zerolag.teams import build as team_build
from zerolag.teams.drafts import drafts_of
from zerolag.teams.models import TeamBuild

FAILED = "Some test cases still fail."


class FakeBuilds:
    """Stands in for `run_build`: records the order, finishes each build ready (or failed for
    a project in `fail`), and can hold one project's build until `release` is set."""

    def __init__(self, app):
        self.app = app
        self.order: list[str] = []
        self.fail: set[str] = set()
        self.hold: str | None = None
        self.release = asyncio.Event()
        self.started = asyncio.Event()
        self.during: dict[str, object] = {}  # project id -> a callback run while it builds

    async def __call__(self, app, project_id, build_id, slots=None, candidate=False, **kw):
        self.order.append(project_id)
        try:
            if project_id in self.during:
                await self.during[project_id]()
            if project_id == self.hold:
                self.started.set()
                await self.release.wait()
            failed = project_id in self.fail
            await build_mod._finish(
                app,
                project_id,
                build_id,
                None,
                "build_failed" if failed else "ready",
                FAILED if failed else None,
                actor=kw.get("actor", "owner"),
            )
        except asyncio.CancelledError:
            await asyncio.shield(
                build_mod._finish(
                    app, project_id, build_id, None, "build_failed", build_mod.INTERRUPTED_MESSAGE
                )
            )
            raise
        finally:
            build_mod._running.discard(project_id)


@pytest.fixture
def fake(app, monkeypatch):
    f = FakeBuilds(app)
    monkeypatch.setattr(build_mod, "run_build", f)
    return f


async def _call(app, db, project, name, data):
    out = await dispatch(name, data, db=db, project=project, app=app, collaborator=False)
    await db.commit()
    assert not out.is_error, out.result
    return out


async def _team_lead(app, oid, members: list[dict], drafts: dict[str, dict]) -> str:
    """A lead project with its drafts and a submitted team plan (status `prd`)."""
    async with app.state.sessionmaker() as db:
        lead = Project(owner_id=oid, title="Lead", prompt="A team", status="conversing")
        db.add(lead)
        await db.commit()
        for key, plan in drafts.items():
            await _call(app, db, lead, "submit_member_plan", {"key": key, "plan": plan})
        await _call(app, db, lead, "submit_prd", employee_prd(team=_team(*members)))
        await db.refresh(lead)
        assert lead.status == "prd"
        return lead.id


async def _ids(app, lead_id) -> dict[str, str]:
    async with app.state.sessionmaker() as db:
        return {k: p.id for k, p in (await drafts_of(db, lead_id)).items()}


async def _tb(app, lead_id) -> TeamBuild:
    async with app.state.sessionmaker() as db:
        return await db.scalar(
            select(TeamBuild)
            .where(TeamBuild.lead_project_id == lead_id)
            .order_by(TeamBuild.created_at.desc())
            .limit(1)
        )


async def _lead(app, lead_id) -> Project:
    async with app.state.sessionmaker() as db:
        return await db.get(Project, lead_id)


async def _employee(app, pid) -> Employee | None:
    async with app.state.sessionmaker() as db:
        return await db.scalar(select(Employee).where(Employee.project_id == pid))


async def _can_ask(app, oid, lead_id) -> list[str]:
    async with app.state.sessionmaker() as db:
        return [m.project_id for m in await members_for(db, oid, lead_id)]


async def _name(app, oid, pid) -> str:
    async with app.state.sessionmaker() as db:
        return await name_of(db, oid, pid)


async def _reused_chat(app, oid, deployed="running", title="Helpdesk") -> str:
    async with app.state.sessionmaker() as db:
        pid = await _agent(db, SimpleNamespace(id=oid), "chat", deployed, title)
        await db.commit()
        return pid


async def test_approve_builds_in_order_then_activates_lead(app, fake):
    c, oid = await _login(app)
    chat = await _reused_chat(app, oid)
    lead_id = await _team_lead(
        app,
        oid,
        [_new("a"), _new("e"), _new("b"), _reuse(chat)],
        {"a": _io("Writer"), "e": employee_prd(name="Researcher"), "b": _io("Checker")},
    )
    ids = await _ids(app, lead_id)
    seen: dict[str, tuple] = {}

    async def while_b_builds():
        seen["b"] = (
            await _employee(app, ids["e"]) is not None,
            await _employee(app, lead_id) is not None,
        )

    fake.during[ids["b"]] = while_b_builds
    r = await c.post(f"/api/projects/{lead_id}/approve", json={})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "building"
    async with app.state.sessionmaker() as db:
        for pid in (lead_id, ids["a"], ids["b"], ids["e"]):
            v = await db.scalar(select(PrdVersion).where(PrdVersion.project_id == pid))
            assert v.approved_at is not None
    await settle()

    assert fake.order == [ids["a"], ids["b"]]
    assert seen["b"] == (True, False)  # the employee member was active, the lead not yet
    tb = await _tb(app, lead_id)
    assert tb.status == "ready" and tb.error is None
    assert [(s["action"], s["status"]) for s in tb.steps] == [
        ("build", "done"),
        ("activate", "done"),
        ("build", "done"),
        ("reuse", "done"),
    ]
    assert [s["kind"] for s in tb.steps] == ["io", "employee", "io", "chat"]
    lead = await _lead(app, lead_id)
    assert lead.status == "ready"
    assert (await _employee(app, lead_id)).status == "active"
    assert await _can_ask(app, oid, lead_id) == [ids["a"], ids["e"], ids["b"], chat]
    for key in ("a", "b"):
        assert (await _lead(app, ids[key])).status == "ready"
    r = await c.get(f"/api/projects/{lead_id}/team-build")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ready" and body["error"] is None
    assert set(body["steps"][0]) == {"name", "kind", "action", "status", "error", "agentId"}
    assert body["steps"][3]["name"] == "Helpdesk name"
    await c.aclose()


async def test_failure_stops_and_keeps_built(app, fake):
    c, oid = await _login(app)
    lead_id = await _team_lead(
        app,
        oid,
        [_new("a"), _new("b"), _new("e")],
        {"a": _io("Writer"), "b": _io("Checker"), "e": employee_prd(name="Researcher")},
    )
    ids = await _ids(app, lead_id)
    fake.fail.add(ids["b"])
    assert (await c.post(f"/api/projects/{lead_id}/approve", json={})).status_code == 200
    await settle()

    assert fake.order == [ids["a"], ids["b"]]
    tb = await _tb(app, lead_id)
    expected = TEAM_BUILD_FAILED.format(name="Checker", reason=FAILED)
    assert tb.status == "failed" and tb.error == expected
    assert [s["status"] for s in tb.steps] == ["done", "failed", "waiting"]
    assert tb.steps[1]["error"] == FAILED
    assert (await _lead(app, ids["a"])).status == "ready"
    assert await _employee(app, ids["e"]) is None
    assert await _employee(app, lead_id) is None
    lead = await _lead(app, lead_id)
    assert lead.status == "prd"  # never activated: it can be re-planned or approved again
    assert lead.messages[-1]["role"] == "assistant" and lead.messages[-1]["text"] == expected
    body = (await c.get(f"/api/projects/{lead_id}/team-build")).json()
    assert body["status"] == "failed" and body["error"] == expected
    await c.aclose()


async def test_retry_resumes_from_failed(app, fake):
    c, oid = await _login(app)
    lead_id = await _team_lead(
        app,
        oid,
        [_new("a"), _new("b"), _new("e")],
        {"a": _io("Writer"), "b": _io("Checker"), "e": employee_prd(name="Researcher")},
    )
    ids = await _ids(app, lead_id)
    fake.fail.add(ids["b"])
    await c.post(f"/api/projects/{lead_id}/approve", json={})
    await settle()
    fake.fail.clear()

    r = await c.post(f"/api/projects/{lead_id}/team-build/retry", json={})
    assert r.status_code == 200, r.text
    await settle()
    assert fake.order == [ids["a"], ids["b"], ids["b"]]
    tb = await _tb(app, lead_id)
    assert tb.status == "ready" and [s["status"] for s in tb.steps] == ["done"] * 3
    assert (await _lead(app, lead_id)).status == "ready"
    assert await _can_ask(app, oid, lead_id) == [ids["a"], ids["b"], ids["e"]]
    # nothing left to retry
    r = await c.post(f"/api/projects/{lead_id}/team-build/retry", json={})
    assert r.status_code == 409
    await c.aclose()


async def test_restart_then_retry_resumes(app, fake):
    c, oid = await _login(app)
    lead_id = await _team_lead(
        app, oid, [_new("a"), _new("b")], {"a": _io("Writer"), "b": _io("Checker")}
    )
    ids = await _ids(app, lead_id)
    fake.hold = ids["b"]
    await c.post(f"/api/projects/{lead_id}/approve", json={})
    await asyncio.wait_for(fake.started.wait(), 10)
    # a restart: running work is cancelled, then startup recovery runs
    await build_mod.stop_builds()
    await build_mod.recover_interrupted(app)
    await team_build.recover_team_builds(app)

    tb = await _tb(app, lead_id)
    assert tb.status == "failed" and tb.error == build_mod.INTERRUPTED_MESSAGE
    assert [s["status"] for s in tb.steps] == ["done", "failed"]
    assert (await _lead(app, lead_id)).status == "prd"

    fake.hold = None
    r = await c.post(f"/api/projects/{lead_id}/team-build/retry", json={})
    assert r.status_code == 200, r.text
    await settle()
    assert fake.order == [ids["a"], ids["b"], ids["b"]]
    assert (await _tb(app, lead_id)).status == "ready"
    assert (await _lead(app, lead_id)).status == "ready"
    await c.aclose()


async def test_approve_rechecks_members(app, fake):
    c, oid = await _login(app)
    gone = await _reused_chat(app, oid, title="Gone")
    lead_id = await _team_lead(app, oid, [_reuse(gone), _new("a")], {"a": _io("Writer")})
    async with app.state.sessionmaker() as db:
        await db.delete(await db.get(Project, gone))
        await db.commit()
    r = await c.post(f"/api/projects/{lead_id}/approve", json={})
    assert r.status_code == 409 and r.json()["detail"] == MEMBER_NOT_FOUND

    turned = await _reused_chat(app, oid, title="Turned")
    lead2 = await _team_lead(app, oid, [_reuse(turned)], {})
    async with app.state.sessionmaker() as db:
        v = await db.scalar(select(PrdVersion).where(PrdVersion.project_id == turned))
        v.data = {**v.data, "template": "task"}
        await db.commit()
    r = await c.post(f"/api/projects/{lead2}/approve", json={})
    assert r.status_code == 409 and r.json()["detail"] == TASK_MEMBER

    await settle()
    assert fake.order == []
    for pid in (lead_id, lead2):
        assert await _tb(app, pid) is None
        assert (await _lead(app, pid)).status == "prd"
    async with app.state.sessionmaker() as db:
        v = await db.scalar(select(PrdVersion).where(PrdVersion.project_id == lead_id))
        assert v.approved_at is None
    await c.aclose()


async def test_change_builds_only_new_members(app, fake):
    c, oid = await _login(app)
    lead_id = await _team_lead(
        app,
        oid,
        [_new("a"), _new("e")],
        {"a": _io("Writer"), "e": employee_prd(name="Researcher")},
    )
    await c.post(f"/api/projects/{lead_id}/approve", json={})
    await settle()
    ids = await _ids(app, lead_id)
    assert (await _lead(app, lead_id)).status == "ready"

    # "add a fact-checker": a new plan version with one more draft member
    async with app.state.sessionmaker() as db:
        lead = await db.get(Project, lead_id)
        await _call(app, db, lead, "submit_member_plan", {"key": "f", "plan": _io("Fact checker")})
        await _call(
            app, db, lead, "submit_prd", employee_prd(team=_team(_new("a"), _new("e"), _new("f")))
        )
    ids = await _ids(app, lead_id)
    r = await c.post(f"/api/projects/{lead_id}/approve", json={})
    assert r.status_code == 200, r.text
    await settle()

    assert fake.order == [ids["a"], ids["f"]]
    tb = await _tb(app, lead_id)
    assert tb.status == "ready" and tb.prd_version == 2
    assert [s["status"] for s in tb.steps] == ["done"] * 3
    assert await _can_ask(app, oid, lead_id) == [ids["a"], ids["e"], ids["f"]]
    assert (await _employee(app, lead_id)).prd_version == 2
    await c.aclose()


async def test_ready_message_names_undeployed(app, fake):
    c, oid = await _login(app)
    chat = await _reused_chat(app, oid)
    lead_id = await _team_lead(
        app,
        oid,
        [_new("a"), _reuse(chat), _new("e")],
        {"a": _io("Writer"), "e": employee_prd(name="Researcher")},
    )
    await c.post(f"/api/projects/{lead_id}/approve", json={})
    await settle()
    ids = await _ids(app, lead_id)
    lead_name = await _name(app, oid, lead_id)
    names = [await _name(app, oid, pid) for pid in (ids["a"], chat, ids["e"])]
    assert names[0] == "Writer"
    expected = (
        TEAM_READY.format(lead=lead_name, members=f"{names[0]}, {names[1]} and {names[2]}")
        + " "
        + NEEDS_DEPLOY.format(names="Writer", lead=lead_name, them_it="it")
    )
    lead = await _lead(app, lead_id)
    assert lead.messages[-1]["role"] == "assistant"
    assert lead.messages[-1]["text"] == expected
    await c.aclose()


async def test_collaborator_cannot_approve_team(app, fake):
    c, oid = await _login(app)
    lead_id = await _team_lead(app, oid, [_new("a")], {"a": _io("Writer")})
    helper, hid = await _login(app)
    async with app.state.sessionmaker() as db:
        db.add(ProjectCollaborator(project_id=lead_id, user_id=hid))
        await db.commit()
    r = await helper.post(f"/api/projects/{lead_id}/approve", json={})
    assert r.status_code in (403, 409)
    await settle()
    assert fake.order == [] and await _tb(app, lead_id) is None
    await helper.aclose()
    await c.aclose()


async def test_team_build_route_owner_only(app, fake):
    c, oid = await _login(app)
    lead_id = await _team_lead(app, oid, [_new("a")], {"a": _io("Writer")})
    assert (await c.get(f"/api/projects/{lead_id}/team-build")).status_code == 404
    await c.post(f"/api/projects/{lead_id}/approve", json={})
    await settle()
    helper, hid = await _login(app)
    stranger, _ = await _login(app)
    async with app.state.sessionmaker() as db:
        db.add(ProjectCollaborator(project_id=lead_id, user_id=hid))
        await db.commit()
    assert (await helper.get(f"/api/projects/{lead_id}/team-build")).status_code == 403
    r = await helper.post(f"/api/projects/{lead_id}/team-build/retry", json={})
    assert r.status_code == 403
    assert (await stranger.get(f"/api/projects/{lead_id}/team-build")).status_code == 404
    assert (await c.get(f"/api/projects/{lead_id}/team-build")).status_code == 200
    for client in (c, helper, stranger):
        await client.aclose()


async def test_draft_member_cannot_be_approved_alone(app, fake):
    c, oid = await _login(app)
    lead_id = await _team_lead(app, oid, [_new("a")], {"a": _io("Writer")})
    ids = await _ids(app, lead_id)
    r = await c.post(f"/api/projects/{ids['a']}/approve", json={})
    assert r.status_code == 409
    assert r.json()["detail"] == "This agent is part of a team plan. Approve the team instead."
    await settle()
    assert fake.order == []
    async with app.state.sessionmaker() as db:
        assert await db.scalar(select(Build.id).where(Build.project_id == ids["a"])) is None
    await c.aclose()


# --- batch B review fixes ----------------------------------------------------------------------


async def test_failed_active_lead_stays_ready_and_takes_a_turn(app, fake, upstream_mock):
    c, oid = await _login(app)
    lead_id = await _team_lead(app, oid, [_new("a")], {"a": _io("Writer")})
    await c.post(f"/api/projects/{lead_id}/approve", json={})
    await settle()
    assert (await _lead(app, lead_id)).status == "ready"
    # a team change whose new member fails
    async with app.state.sessionmaker() as db:
        lead = await db.get(Project, lead_id)
        await _call(app, db, lead, "submit_member_plan", {"key": "f", "plan": _io("Fact checker")})
        await _call(app, db, lead, "submit_prd", employee_prd(team=_team(_new("a"), _new("f"))))
    ids = await _ids(app, lead_id)
    fake.fail.add(ids["f"])
    assert (await c.post(f"/api/projects/{lead_id}/approve", json={})).status_code == 200
    await settle()
    assert (await _tb(app, lead_id)).status == "failed"
    lead = await _lead(app, lead_id)
    assert lead.status == "ready"
    assert lead.messages[-1]["text"].startswith("Fact checker couldn't be built:")
    employee = await _employee(app, lead_id)
    assert employee.status == "active" and employee.prd_version == 1  # still the earlier plan
    assert await _can_ask(app, oid, lead_id) == [ids["a"]]
    Script(upstream_mock, _msg([say("Sure, what should change?")], stop="end_turn"))
    p = await _turn(app, lead_id, "Make the checker stricter")
    assert p.messages[-1]["text"] == "Sure, what should change?"
    # the failed team build can still be retried
    fake.fail.clear()
    assert (await c.post(f"/api/projects/{lead_id}/team-build/retry", json={})).status_code == 200
    await settle()
    assert await _can_ask(app, oid, lead_id) == [ids["a"], ids["f"]]
    await c.aclose()


async def test_failed_new_lead_can_be_replanned_and_approved(app, fake, upstream_mock):
    c, oid = await _login(app)
    lead_id = await _team_lead(
        app, oid, [_new("a"), _new("b")], {"a": _io("Writer"), "b": _io("Checker")}
    )
    ids = await _ids(app, lead_id)
    fake.fail.add(ids["b"])
    await c.post(f"/api/projects/{lead_id}/approve", json={})
    await settle()
    assert (await _lead(app, lead_id)).status == "prd"
    Script(upstream_mock, _msg([say("Let's drop the checker.")], stop="end_turn"))
    p = await _turn(app, lead_id, "Drop the checker")
    assert p.status == "prd"
    async with app.state.sessionmaker() as db:
        lead = await db.get(Project, lead_id)
        await _call(app, db, lead, "submit_prd", employee_prd(team=_team(_new("a"))))
    r = await c.post(f"/api/projects/{lead_id}/approve", json={})
    assert r.status_code == 200, r.text
    await settle()
    assert fake.order == [ids["a"], ids["b"]]  # a was already built: not rebuilt
    assert (await _tb(app, lead_id)).status == "ready"
    assert (await _lead(app, lead_id)).status == "ready"
    assert await _can_ask(app, oid, lead_id) == [ids["a"]]
    await c.aclose()


async def test_retry_after_member_deleted_refuses_and_replan_works(app, fake):
    c, oid = await _login(app)
    gone = await _reused_chat(app, oid, title="Gone")
    lead_id = await _team_lead(app, oid, [_new("a"), _reuse(gone)], {"a": _io("Writer")})
    ids = await _ids(app, lead_id)
    fake.fail.add(ids["a"])
    await c.post(f"/api/projects/{lead_id}/approve", json={})
    await settle()
    async with app.state.sessionmaker() as db:
        await db.delete(await db.get(Project, gone))
        await db.commit()
    fake.fail.clear()
    r = await c.post(f"/api/projects/{lead_id}/team-build/retry", json={})
    assert r.status_code == 409 and r.json()["detail"] == MEMBER_NOT_FOUND
    assert (await _lead(app, lead_id)).status == "prd"
    async with app.state.sessionmaker() as db:
        lead = await db.get(Project, lead_id)
        await _call(app, db, lead, "submit_prd", employee_prd(team=_team(_new("a"))))
    assert (await c.post(f"/api/projects/{lead_id}/approve", json={})).status_code == 200
    await settle()
    assert (await _tb(app, lead_id)).status == "ready"
    assert await _can_ask(app, oid, lead_id) == [ids["a"]]
    await c.aclose()


async def test_unexpected_step_error_names_the_member(app, fake, monkeypatch):
    c, oid = await _login(app)
    lead_id = await _team_lead(
        app, oid, [_new("a"), _new("e")], {"a": _io("Writer"), "e": employee_prd(name="Researcher")}
    )

    async def boom(app_, project_id, actor):
        raise RuntimeError("database fell over")

    monkeypatch.setattr(team_build, "_activate_member", boom)
    await c.post(f"/api/projects/{lead_id}/approve", json={})
    await settle()
    tb = await _tb(app, lead_id)
    assert [s["status"] for s in tb.steps] == ["done", "failed"]
    name = tb.steps[1]["name"]
    assert tb.steps[1]["error"] == ERROR_MESSAGE
    assert tb.error == TEAM_BUILD_FAILED.format(name=name, reason=ERROR_MESSAGE)
    assert (
        name != await _name(app, oid, lead_id)
        and name == (await _lead(app, (await _ids(app, lead_id))["e"])).title
    )
    assert "database" not in tb.error
    await c.aclose()


async def test_lead_gone_settles_the_team_build(app, fake, monkeypatch):
    c, oid = await _login(app)
    lead_id = await _team_lead(app, oid, [_new("a")], {"a": _io("Writer")})

    async def gone(db, row):
        return None

    monkeypatch.setattr(team_build, "_lead_of", gone)
    await c.post(f"/api/projects/{lead_id}/approve", json={})
    await settle()
    tb = await _tb(app, lead_id)
    assert tb.status == "failed" and tb.error == team_build.LEAD_GONE
    assert tb.ended_at is not None
    await c.aclose()


# --- final review fixes ------------------------------------------------------------------------


async def test_restart_after_member_built_doesnt_rebuild_it(app, fake, monkeypatch):
    """A restart between a member's build finishing and its step being marked done: Try again
    skips the member that is already built (or activated) at its approved version."""
    c, oid = await _login(app)
    lead_id = await _team_lead(
        app,
        oid,
        [_new("a"), _new("e"), _new("b")],
        {"a": _io("Writer"), "e": employee_prd(name="Researcher"), "b": _io("Checker")},
    )
    ids = await _ids(app, lead_id)
    real_set_step = team_build._set_step
    interrupted = {"b": False}

    async def restart_before_done(app_, team_build_id, index, status):
        if index == 2 and status == "done" and not interrupted["b"]:
            interrupted["b"] = True
            raise asyncio.CancelledError  # the restart, after b's build finished
        await real_set_step(app_, team_build_id, index, status)

    monkeypatch.setattr(team_build, "_set_step", restart_before_done)
    await c.post(f"/api/projects/{lead_id}/approve", json={})
    await settle()
    await team_build.recover_team_builds(app)
    tb = await _tb(app, lead_id)
    assert tb.status == "failed" and [s["status"] for s in tb.steps] == ["done", "done", "failed"]
    assert fake.order == [ids["a"], ids["b"]]
    # the employee member activated earlier: mark its step unfinished too, as if interrupted
    async with app.state.sessionmaker() as db:
        row = await db.get(TeamBuild, tb.id)
        steps = [dict(s) for s in row.steps]
        steps[1]["status"] = "failed"
        row.steps = steps
        await db.commit()
    versions_before = (await _employee(app, ids["e"])).prd_version

    r = await c.post(f"/api/projects/{lead_id}/team-build/retry", json={})
    assert r.status_code == 200, r.text
    await settle()
    assert fake.order == [ids["a"], ids["b"]]  # b wasn't built again
    tb = await _tb(app, lead_id)
    assert tb.status == "ready" and [s["status"] for s in tb.steps] == ["done"] * 3
    assert (await _employee(app, ids["e"])).prd_version == versions_before
    assert await _can_ask(app, oid, lead_id) == [ids["a"], ids["e"], ids["b"]]
    await c.aclose()


async def test_dropping_the_team_clears_the_leads_can_ask(app, fake):
    """The team plan owns the lead's Can ask list: a new plan without a team ends the team."""
    from zerolag.teams.limits import is_lead

    c, oid = await _login(app)
    lead_id = await _team_lead(app, oid, [_new("a")], {"a": _io("Writer")})
    await c.post(f"/api/projects/{lead_id}/approve", json={})
    await settle()
    ids = await _ids(app, lead_id)
    assert await _can_ask(app, oid, lead_id) == [ids["a"]]

    async with app.state.sessionmaker() as db:
        lead = await db.get(Project, lead_id)
        await _call(app, db, lead, "submit_prd", employee_prd(name="Solo"))
    r = await c.post(f"/api/projects/{lead_id}/approve", json={})
    assert r.status_code == 200, r.text
    assert await _can_ask(app, oid, lead_id) == []
    async with app.state.sessionmaker() as db:
        assert not await is_lead(db, lead_id)
    assert (await _employee(app, lead_id)).prd_version == 2
    await c.aclose()


async def test_plain_employee_keeps_hand_added_can_ask(app, fake):
    """An employee whose active plan never had a team keeps the Can ask list set by hand."""
    from zerolag.handoffs.members import set_can_ask

    c, oid = await _login(app)
    chat = await _reused_chat(app, oid)
    async with app.state.sessionmaker() as db:
        emp = Project(owner_id=oid, title="Solo", prompt="An employee", status="conversing")
        db.add(emp)
        await db.commit()
        await _call(app, db, emp, "submit_prd", employee_prd(name="Solo"))
        emp_id = emp.id
    assert (await c.post(f"/api/projects/{emp_id}/approve", json={})).status_code == 200
    async with app.state.sessionmaker() as db:
        await set_can_ask(db, oid, emp_id, [chat])
        await db.commit()
        emp = await db.get(Project, emp_id)
        await _call(app, db, emp, "submit_prd", employee_prd(name="Solo two"))
    assert (await c.post(f"/api/projects/{emp_id}/approve", json={})).status_code == 200
    assert await _can_ask(app, oid, emp_id) == [chat]
    await c.aclose()
