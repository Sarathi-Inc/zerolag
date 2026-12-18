"""Build from your own AI tool, plan 2 task 4: approving a plan from a token. Safe plans approve
at once; an AI employee's plan (it goes live at once) and one adding risky actions become
confirmation requests the owner answers in Zerolag."""

# ruff: noqa: F401, F811

import asyncio
import copy

import pytest
from sqlalchemy import select
from test_account_mcp import _error, running, session
from test_builder_employees import EMPLOYEE, employee_prd
from test_generate_build import PRD, _login, _project
from test_memory_jobs import _owner
from test_outside_routes import _assert_public_headers, _auth
from test_outside_tasks import running_app, settings
from test_personal_tokens import _make

from zerolag.builder.models import BuilderTurn, PrdVersion, Project
from zerolag.builder.turns import BUSY
from zerolag.employees.models import Employee
from zerolag.generate import build as build_mod
from zerolag.outside.models import TokenEvent, TokenRequest
from zerolag.public_api.risk import risky_additions

DECIDE = "/api/token-requests/{}/decision"


@pytest.fixture(autouse=True)
def _no_build_run(monkeypatch):
    """Approve starts a background build: here the build task does nothing."""

    async def idle(app, project_id, build_id, actor="owner", actor_user_id=None):
        build_mod._running.discard(project_id)

    monkeypatch.setattr(build_mod, "run_build", idle)


def _employee(**over) -> dict:
    data = {**employee_prd(**over), "modelTier": PRD["modelTier"], "version": 1, "changed": []}
    return data


async def _employee_project(app, oid: str, **over) -> str:
    return await _project(app, oid, **_employee(**over))


def _plan(apps=None, tools=None) -> dict:
    data: dict = {"tools": tools or []}
    if apps is not None:
        data["employee"] = {"apps": apps}
    return data


# --- risky_additions ---------------------------------------------------------------------------


def test_read_actions_are_not_risky():
    latest = _plan([{"app": "gmail", "actions": ["GMAIL_FETCH_EMAILS", "GMAIL_LIST_LABELS"]}])
    assert risky_additions(None, latest) == []


def test_added_actions_that_act_are_named_once():
    latest = _plan(
        [
            {"app": "gmail", "actions": ["GMAIL_FETCH_EMAILS", "GMAIL_SEND_EMAIL", "GMAIL_REPLY"]},
            {"app": "google_calendar", "actions": ["GOOGLECALENDAR_DELETE_EVENT"]},
        ]
    )
    assert risky_additions(None, latest) == ["sends with Gmail", "deletes with Google Calendar"]
    # what the approved plan already had isn't added
    previous = _plan([{"app": "gmail", "actions": ["GMAIL_SEND_EMAIL", "GMAIL_REPLY"]}])
    assert risky_additions(previous, latest) == ["deletes with Google Calendar"]
    # an unknown name counts as a write
    assert risky_additions(None, _plan([{"app": "x", "actions": ["X_FROB"]}])) == ["writes with X"]


def test_all_actions_counts_as_risky():
    latest = _plan([{"app": "slack", "actions": None}])
    assert risky_additions(None, latest) == ["all Slack actions"]
    narrow = _plan([{"app": "slack", "actions": ["SLACK_LIST_CHANNELS"]}])
    assert risky_additions(narrow, latest) == ["all Slack actions"]
    # already every action: nothing added, and narrowing adds nothing
    assert risky_additions(latest, latest) == []
    assert risky_additions(latest, narrow) == []


def test_a_browser_tool_is_risky():
    assert risky_additions(None, _plan(tools=["web_search", "browser_task"])) == ["the browser"]
    both = _plan(tools=["browser_task", "browser_status"])
    assert risky_additions(None, both) == ["the browser"]
    assert risky_additions(both, both) == []


# --- POST /v1/agents/{id}/plan/approve --------------------------------------------------------


async def _world(app, *, confirm=True, **plan):
    """(signed-in client, owner id, agent id, token plaintext) for a plan in `prd`."""
    c, oid = await _login(app)
    pid = await _project(app, oid, **plan)
    _t, plain = await _make(app, oid, permissions=["build"], confirm_risky=confirm)
    return c, oid, pid, plain


def _url(pid: str) -> str:
    return f"/v1/agents/{pid}/plan/approve"


async def _status(app, pid: str) -> str:
    async with app.state.sessionmaker() as db:
        return (await db.get(Project, pid)).status


async def test_a_safe_plan_approves_at_once_and_builds(app, client):
    _c, _oid, pid, plain = await _world(app, tools=["web_search"])
    r = await client.post(_url(pid), headers=_auth(plain))
    assert r.status_code == 200, r.text
    _assert_public_headers(r)
    assert r.json() == {"status": "building", "build": {"status": "building"}}
    assert await _status(app, pid) == "building"
    async with app.state.sessionmaker() as db:
        v1 = await db.scalar(select(PrdVersion).where(PrdVersion.project_id == pid))
        assert v1.approved_at is not None
        assert await db.scalar(select(TokenRequest)) is None
        [event] = (await db.scalars(select(TokenEvent))).all()
    assert (event.call, event.outcome, event.project_id) == ("approve_plan", "done", pid)
    # approving again is the Studio's refusal, as a plain sentence
    r = await client.post(_url(pid), headers=_auth(plain))
    assert r.status_code == 409 and isinstance(r.json()["detail"], str)


async def test_a_plan_adding_the_browser_becomes_a_request(app, client):
    c, _oid, pid, plain = await _world(app, tools=["browser_task"], changed=["tools"])
    r = await client.post(_url(pid), headers=_auth(plain))
    assert r.status_code == 202, r.text
    req = r.json()["request"]
    assert req["call"] == "approve_plan" and req["status"] == "pending"
    assert req["summary"] == "Approve plan version 1 of Refund helper: adds the browser"
    assert await _status(app, pid) == "prd"  # nothing approved yet
    listed = (await c.get("/api/token-requests")).json()["requests"]
    assert listed[0]["changes"] == ["tools"] and listed[0]["stale"] is False
    async with app.state.sessionmaker() as db:
        row = await db.get(TokenRequest, req["id"])
        assert (row.pin_json, row.payload_json) == ({"plan": 1}, {"model_tier": None})
        event = await db.scalar(select(TokenEvent))
    assert event.outcome == "requested" and event.project_id == pid

    r = await c.post(DECIDE.format(req["id"]), json={"approve": True})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "approved" and r.json()["result"] == {"status": "building"}
    assert await _status(app, pid) == "building"


async def test_with_confirmations_off_a_risky_plan_approves_at_once(app, client):
    _c, _oid, pid, plain = await _world(app, confirm=False, tools=["browser_task"])
    r = await client.post(_url(pid), headers=_auth(plain))
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "building"


async def test_an_employee_plan_is_a_request_and_approving_activates_it(app, client):
    c, oid = await _login(app)
    narrow = {**EMPLOYEE, "apps": [{"app": "gmail", "actions": ["GMAIL_FETCH_EMAILS"]}]}
    pid = await _employee_project(app, oid, employee=narrow)  # only reads, still goes live
    _t, plain = await _make(app, oid, permissions=["build"])
    r = await client.post(_url(pid), headers=_auth(plain))
    assert r.status_code == 202, r.text
    req = r.json()["request"]
    assert req["summary"] == "Put plan version 1 of Inbox summariser live"
    async with app.state.sessionmaker() as db:
        assert await db.scalar(select(Employee).where(Employee.project_id == pid)) is None

    r = await c.post(DECIDE.format(req["id"]), json={"approve": True})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "approved" and r.json()["result"] == {"status": "ready"}
    async with app.state.sessionmaker() as db:
        employee = await db.scalar(select(Employee).where(Employee.project_id == pid))
    assert employee is not None and employee.status == "active" and employee.prd_version == 1
    assert await _status(app, pid) == "ready"


async def test_an_employee_plan_approves_at_once_with_confirmations_off(app, client):
    _c, oid = await _login(app)
    pid = await _employee_project(app, oid)
    _t, plain = await _make(app, oid, permissions=["build"], confirm_risky=False)
    r = await client.post(_url(pid), headers=_auth(plain))
    assert r.status_code == 200, r.text
    assert r.json() == {"status": "ready", "build": None}


async def test_a_newer_plan_before_approval_is_stale(app, client):
    c, oid, pid, plain = await _world(app, tools=["browser_task"])
    r = await client.post(_url(pid), headers=_auth(plain))
    rid = r.json()["request"]["id"]
    async with app.state.sessionmaker() as db:
        data = {**copy.deepcopy(PRD), "tools": ["browser_task"], "version": 2}
        db.add(PrdVersion(project_id=pid, owner_id=oid, version=2, data=data))
        await db.commit()
    assert (await c.get("/api/token-requests")).json()["requests"][0]["stale"] is True
    r = await c.post(DECIDE.format(rid), json={"approve": True})
    assert r.json()["status"] == "stale"
    assert await _status(app, pid) == "prd"


async def test_an_approved_version_is_stale(app, client):
    c, _oid, pid, plain = await _world(app, tools=["browser_task"])
    rid = (await client.post(_url(pid), headers=_auth(plain))).json()["request"]["id"]
    assert (await c.post(f"/api/projects/{pid}/approve", json={})).status_code == 200
    r = await c.post(DECIDE.format(rid), json={"approve": True})
    assert r.json()["status"] == "stale"


async def test_the_tier_override_reaches_the_approval(app, client):
    _c, _oid, pid, plain = await _world(app)
    h = _auth(plain)
    r = await client.post(_url(pid), json={"model_tier": "large"}, headers=h)
    assert r.status_code == 422 and isinstance(r.json()["detail"], str)
    r = await client.post(_url(pid), content=b"not json", headers=h)
    assert r.status_code == 422
    r = await client.post(_url(pid), json={"model_tier": "standard"}, headers=h)
    assert r.status_code == 200, r.text
    async with app.state.sessionmaker() as db:
        versions = (
            await db.scalars(
                select(PrdVersion).where(PrdVersion.project_id == pid).order_by(PrdVersion.version)
            )
        ).all()
    assert [v.version for v in versions] == [1, 2]
    assert versions[1].data["modelTier"]["tier"] == "standard"
    assert versions[1].approved_at is not None


async def test_the_tier_override_rides_the_request(app, client):
    c, _oid, pid, plain = await _world(app, tools=["browser_task"])
    r = await client.post(_url(pid), json={"model_tier": "standard"}, headers=_auth(plain))
    rid = r.json()["request"]["id"]
    r = await c.post(DECIDE.format(rid), json={"approve": True})
    assert r.json()["status"] == "approved", r.text
    async with app.state.sessionmaker() as db:
        latest = await db.scalar(
            select(PrdVersion)
            .where(PrdVersion.project_id == pid)
            .order_by(PrdVersion.version.desc())
        )
    assert latest.version == 2 and latest.data["modelTier"]["tier"] == "standard"


async def test_an_open_token_turn_makes_it_busy(app, client):
    _c, oid, pid, plain = await _world(app)
    async with app.state.sessionmaker() as db:
        db.add(BuilderTurn(project_id=pid, owner_id=oid, status="running", input_json="x"))
        await db.commit()
    r = await client.post(_url(pid), headers=_auth(plain))
    assert r.status_code == 409 and r.json() == {"detail": BUSY}
    assert await _status(app, pid) == "prd"


async def test_reach_and_permission(app, client):
    _c, oid, pid, _plain = await _world(app)
    _t, reader = await _make(app, oid, permissions=["read"])
    r = await client.post(_url(pid), headers=_auth(reader))
    assert r.status_code == 403
    _t, elsewhere = await _make(app, oid, permissions=["build"], all_agents=False)
    r = await client.post(_url(pid), headers=_auth(elsewhere))
    assert r.status_code == 404 and r.json() == {"detail": "That agent wasn't found."}


async def test_approve_plan_over_mcp(running, client):
    app = running
    oid, _ = await _owner(app)
    safe = await _project(app, oid)
    risky = await _project(app, oid, tools=["browser_task"])
    _t, plain = await _make(app, oid, permissions=["build"])
    async with session(app, plain) as mcp:
        r = await mcp.call_tool("approve_plan", {"agent_id": safe})
        assert not r.is_error, r.content
        assert r.structured_content == {"status": "building", "build": {"status": "building"}}
        r = await mcp.call_tool("approve_plan", {"agent_id": risky, "model_tier": "standard"})
        assert not r.is_error, r.content
        req = r.structured_content["request"]
        assert req["call"] == "approve_plan" and req["status"] == "pending"
        r = await mcp.call_tool("approve_plan", {"agent_id": "prj_x"})
        assert _error(r).endswith(": That agent wasn't found.")
    async with app.state.sessionmaker() as db:
        row = await db.get(TokenRequest, req["id"])
    assert row.payload_json == {"model_tier": "standard"}
