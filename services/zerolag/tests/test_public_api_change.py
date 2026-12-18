"""Build from your own AI tool, plan 2 task 6: improvements, revert and Can ask from a token.
Keeping an improvement or reverting runs at once unless the agent is an AI employee or deployed
and running; changing an active AI employee's Can ask list is a request too. Approving a
request runs the Studio's own logic as the owner."""

# ruff: noqa: F401, F811

import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import select
from test_account_mcp import _error, running, session
from test_employee_improve import GOOD_RULES, FakeReplays
from test_employee_improve import _improve as _improve_employee
from test_employee_improve import _setup as _employee_setup
from test_employees import _employee as _new_employee
from test_generate_build import _login
from test_handoffs_members import _agent
from test_handoffs_members import _employee as _member_employee
from test_improve_api import FIXED, _idle, _reviewed
from test_memory_jobs import _owner
from test_outside_routes import _assert_public_headers, _auth
from test_outside_tasks import running_app, settings
from test_personal_tokens import _make
from test_versions import _two_versions_with_files

from zerolag.accounts.models import User
from zerolag.builder.models import Project
from zerolag.employees.models import Employee
from zerolag.handoffs import members
from zerolag.improve import gate
from zerolag.improve.models import Improvement
from zerolag.outside.models import TokenEvent, TokenRequest
from zerolag.runtime import deploy
from zerolag.runtime.models import AgentRuntime
from zerolag.versions import store as versions_store
from zerolag.versions.models import AgentVersion

DECIDE = "/api/token-requests/{}/decision"
NOT_FOUND = {"detail": "That agent wasn't found."}


@pytest.fixture(autouse=True)
def _key(app):
    app.state.settings = app.state.settings.model_copy(
        update={"zerolag_secret_key": SecretStr(Fernet.generate_key().decode())}
    )


@pytest.fixture
def deploys(monkeypatch) -> list[dict]:
    """A deploy starts nothing; each start is noted."""
    calls: list[dict] = []

    async def fake_start(app_, project_id, rotate_key, rotate_secret=False, build_id=None, **kw):
        calls.append({"project": project_id, "build_id": build_id})
        async with app_.state.sessionmaker() as s:
            return await s.scalar(select(AgentRuntime)), None, None

    monkeypatch.setattr(deploy, "_start_deploy", fake_start)
    return calls


async def _deployed(app, pid: str, build_id: str | None, status: str = "running") -> None:
    async with app.state.sessionmaker() as s:
        owner = (await s.get(Project, pid)).owner_id
        s.add(
            AgentRuntime(
                project_id=pid,
                owner_id=owner,
                deployed_status=status,
                deployed_build_id=build_id,
                slug="x",
            )
        )
        await s.commit()


async def _current(app, pid: str) -> int | None:
    async with app.state.sessionmaker() as s:
        current = await versions_store.current_version(s, pid)
        return current.number if current else None


async def _name(app, oid: str, pid: str) -> str:
    async with app.state.sessionmaker() as s:
        return await members.name_of(s, oid, pid)


def _keep(pid: str, iid: str) -> str:
    return f"/v1/agents/{pid}/improvements/{iid}/keep"


def _revert(pid: str) -> str:
    return f"/v1/agents/{pid}/versions/revert"


def _can_ask(pid: str) -> str:
    return f"/v1/agents/{pid}/can-ask"


# --- improvements ------------------------------------------------------------------------


async def test_keep_on_an_undeployed_agent_runs_at_once(app, client, monkeypatch):
    _c, oid, pid, v2, iid, _ids, _fr = await _reviewed(app, monkeypatch)
    _t, plain = await _make(app, oid, permissions=["build"])
    r = await client.post(_keep(pid, iid), headers=_auth(plain))
    assert r.status_code == 200, r.text
    _assert_public_headers(r)
    assert r.json() == {"version": v2.number + 1, "notice": None}
    assert await _current(app, pid) == v2.number + 1


async def test_keep_on_a_deployed_agent_is_a_request_and_approving_releases(
    app, client, monkeypatch, deploys
):
    c, oid, pid, v2, iid, _ids, _fr = await _reviewed(app, monkeypatch)
    await _deployed(app, pid, v2.build_id)
    _t, plain = await _make(app, oid, permissions=["build"])
    r = await client.post(_keep(pid, iid), json={"accept_warnings": True}, headers=_auth(plain))
    assert r.status_code == 202, r.text
    req = r.json()["request"]
    assert req["call"] == "keep_improvement" and req["status"] == "pending"
    assert req["summary"] == f"Keep the improvement to {await _name(app, oid, pid)}"
    async with app.state.sessionmaker() as s:
        row = await s.get(TokenRequest, req["id"])
        assert row.pin_json == {"improvement": iid, "base": v2.number}
        assert row.payload_json == {"accept_warnings": True, "accepted": []}
        event = await s.scalar(select(TokenEvent))
    assert event.outcome == "requested" and event.project_id == pid
    assert await _current(app, pid) == v2.number and deploys == []

    r = await c.post(DECIDE.format(req["id"]), json={"approve": True})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "approved", r.json()
    assert r.json()["result"] == {"version": v2.number + 1, "notice": None}
    assert await _current(app, pid) == v2.number + 1
    async with app.state.sessionmaker() as s:
        cand = (await s.get(Improvement, iid)).candidate_build_id
    assert deploys == [{"project": pid, "build_id": cand}]


async def test_keep_with_confirmations_off_runs_at_once_and_deploys(
    app, client, monkeypatch, deploys
):
    _c, oid, pid, v2, iid, _ids, _fr = await _reviewed(app, monkeypatch)
    await _deployed(app, pid, v2.build_id)
    _t, plain = await _make(app, oid, permissions=["build"], confirm_risky=False)
    r = await client.post(_keep(pid, iid), headers=_auth(plain))
    assert r.status_code == 200, r.text
    assert r.json()["version"] == v2.number + 1 and len(deploys) == 1


async def test_a_discarded_improvement_makes_the_keep_request_stale(
    app, client, monkeypatch, deploys
):
    c, oid, pid, v2, iid, _ids, _fr = await _reviewed(app, monkeypatch)
    await _deployed(app, pid, v2.build_id)
    _t, plain = await _make(app, oid, permissions=["build"])
    rid = (await client.post(_keep(pid, iid), headers=_auth(plain))).json()["request"]["id"]
    r = await c.post(f"/api/projects/{pid}/improvements/{iid}/discard", json={})
    assert r.status_code == 200, r.text
    assert (await c.get("/api/token-requests")).json()["requests"][0]["stale"] is True
    r = await c.post(DECIDE.format(rid), json={"approve": True})
    assert r.json()["status"] == "stale"
    assert await _current(app, pid) == v2.number and deploys == []


async def test_a_moved_version_makes_the_keep_request_stale(app, client, monkeypatch, deploys):
    c, oid, pid, v2, iid, _ids, _fr = await _reviewed(app, monkeypatch)
    await _deployed(app, pid, v2.build_id)
    _t, plain = await _make(app, oid, permissions=["build"])
    rid = (await client.post(_keep(pid, iid), headers=_auth(plain))).json()["request"]["id"]
    async with app.state.sessionmaker() as s:
        project = await s.get(Project, pid)  # the current version moves without the Studio
        first = await s.scalar(
            select(AgentVersion).where(AgentVersion.project_id == pid, AgentVersion.number == 1)
        )
        project.current_version_id = first.id
        await s.commit()
    r = await c.post(DECIDE.format(rid), json={"approve": True})
    assert r.json()["status"] == "stale"


async def test_keep_refusals_are_sentences(app, client, monkeypatch):
    _c, oid, pid, _v2, iid, _ids, _fr = await _reviewed(app, monkeypatch)
    _t, plain = await _make(app, oid, permissions=["build"])
    h = _auth(plain)
    r = await client.post(_keep(pid, "imp_nope"), headers=h)
    assert r.status_code == 404 and r.json() == {"detail": "That improvement wasn't found."}
    r = await client.post(_keep(pid, iid), json={"accept_warnings": "yes"}, headers=h)
    assert r.status_code == 422 and isinstance(r.json()["detail"], str)
    r = await client.post(_keep(pid, iid), content=b"not json", headers=h)
    assert r.status_code == 422
    r = await client.post(f"/v1/agents/{pid}/improvements/{iid}/discard", headers=h)
    assert r.status_code == 200, r.text
    r = await client.post(_keep(pid, iid), headers=h)
    assert r.status_code == 409
    assert r.json() == {"detail": "Only a proposal waiting for review can be approved."}


async def test_keep_on_an_employee_is_a_request_and_approving_adds_a_version(
    app, client, monkeypatch
):
    fake = FakeReplays({"a": True, "b": False}, {"a": True, "b": True})
    c, oid, employee, _stages = await _employee_setup(app, monkeypatch, fake)
    pid = employee.project_id
    body = await _improve_employee(c, pid)
    assert body["status"] == "review"
    _t, plain = await _make(app, oid, permissions=["build"])
    r = await client.post(_keep(pid, body["id"]), headers=_auth(plain))
    assert r.status_code == 202, r.text
    req = r.json()["request"]
    assert req["summary"] == f"Keep the improvement to {await _name(app, oid, pid)}"
    assert await _current(app, pid) == 1
    r = await c.post(DECIDE.format(req["id"]), json={"approve": True})
    assert r.json()["status"] == "approved", r.json()
    assert r.json()["result"]["version"] == 2
    assert await _current(app, pid) == 2


async def test_start_and_discard_an_improvement(app, client, monkeypatch):
    _c, oid, pid, _v2, iid, _ids, _fr = await _reviewed(app, monkeypatch)
    _t, plain = await _make(app, oid, permissions=["build"])
    h = _auth(plain)
    r = await client.post(
        f"/v1/agents/{pid}/improvements/{iid}/discard", json={"reason": "x" * 301}, headers=h
    )
    assert r.status_code == 422 and isinstance(r.json()["detail"], str)
    r = await client.post(
        f"/v1/agents/{pid}/improvements/{iid}/discard", json={"reason": "Too strict."}, headers=h
    )
    assert r.status_code == 200, r.text
    assert r.json() == {"id": iid, "status": "discarded"}
    async with app.state.sessionmaker() as s:
        assert (await s.get(Improvement, iid)).discard_reason == "Too strict."
    r = await client.post(f"/v1/agents/{pid}/improvements", headers=h)
    assert r.status_code == 202, r.text
    started = r.json()
    assert set(started) == {"id"} and started["id"] != iid
    await _idle()


# --- revert ------------------------------------------------------------------------------


async def test_revert_on_an_undeployed_agent_runs_at_once(app, client):
    _c, oid = await _login(app)
    pid, _b1, _b2, (_v1, v2) = await _two_versions_with_files(app, oid)
    assert await _current(app, pid) == v2.number
    _t, plain = await _make(app, oid, permissions=["build"])
    h = _auth(plain)
    r = await client.post(_revert(pid), json={"version": 9}, headers=h)
    assert r.status_code == 404 and r.json() == {"detail": "No version 9 for this agent."}
    r = await client.post(_revert(pid), json={"version": 0}, headers=h)
    assert r.status_code == 422 and isinstance(r.json()["detail"], str)
    r = await client.post(_revert(pid), json={"version": v2.number}, headers=h)
    assert r.status_code == 409
    r = await client.post(_revert(pid), json={"version": 1}, headers=h)
    assert r.status_code == 200, r.text
    assert r.json() == {"version": 1}
    assert await _current(app, pid) == 1


async def test_revert_on_a_deployed_agent_is_a_request_and_approving_redeploys(
    app, client, deploys
):
    c, oid = await _login(app)
    pid, b1, b2, (_v1, v2) = await _two_versions_with_files(app, oid)
    await _deployed(app, pid, b2)
    _t, plain = await _make(app, oid, permissions=["build"])
    r = await client.post(_revert(pid), json={"version": 1}, headers=_auth(plain))
    assert r.status_code == 202, r.text
    req = r.json()["request"]
    assert req["call"] == "revert_version"
    assert req["summary"] == f"Revert {await _name(app, oid, pid)} to version 1"
    async with app.state.sessionmaker() as s:
        row = await s.get(TokenRequest, req["id"])
    assert (row.pin_json, row.payload_json) == ({"current": v2.number}, {"version": 1})
    assert await _current(app, pid) == v2.number

    r = await c.post(DECIDE.format(req["id"]), json={"approve": True})
    assert r.json()["status"] == "approved", r.json()
    assert r.json()["result"] == {"version": 1}
    assert await _current(app, pid) == 1
    assert deploys == [{"project": pid, "build_id": b1}]


async def test_a_moved_version_makes_the_revert_request_stale(app, client, deploys):
    c, oid = await _login(app)
    pid, _b1, b2, _versions = await _two_versions_with_files(app, oid)
    await _deployed(app, pid, b2)
    _t, plain = await _make(app, oid, permissions=["build"])
    r = await client.post(_revert(pid), json={"version": 1}, headers=_auth(plain))
    rid = r.json()["request"]["id"]
    r = await c.post(f"/api/projects/{pid}/changes/revert", json={"version": 1})
    assert r.status_code == 200, r.text
    r = await c.post(DECIDE.format(rid), json={"approve": True})
    assert r.json()["status"] == "stale"


async def test_revert_on_an_employee_is_a_request(app, client):
    c, oid = await _login(app)
    employee = await _new_employee(app, oid)
    pid = employee.project_id
    async with app.state.sessionmaker() as s:
        await versions_store.add_employee_version(s, pid, oid, 1, GOOD_RULES, "improve")
        await s.commit()
    _t, plain = await _make(app, oid, permissions=["build"])
    r = await client.post(_revert(pid), json={"version": 1}, headers=_auth(plain))
    assert r.status_code == 202, r.text
    rid = r.json()["request"]["id"]
    r = await c.post(DECIDE.format(rid), json={"approve": True})
    assert r.json()["status"] == "approved", r.json()
    assert await _current(app, pid) == 1


# --- Can ask -----------------------------------------------------------------------------


async def _team(app, status: str = "active"):
    c, oid = await _login(app)
    async with app.state.sessionmaker() as db:
        owner = await db.get(User, oid)
        lead = await _member_employee(db, owner, "Lead", status=status)
        a = await _agent(db, owner, "chat", "running", "A")
        b = await _agent(db, owner, "chat", "running", "B")
        await db.commit()
    return c, oid, lead, a, b


async def _listed(app, oid: str, lead: str) -> list[str]:
    async with app.state.sessionmaker() as db:
        return [m.project_id for m in await members.members_for(db, oid, lead)]


async def test_can_ask_on_an_active_employee_is_a_request(app, client):
    c, oid, lead, a, b = await _team(app)
    _t, plain = await _make(app, oid, permissions=["build"])
    r = await client.put(_can_ask(lead), json={"member_ids": [b, a]}, headers=_auth(plain))
    assert r.status_code == 202, r.text
    req = r.json()["request"]
    assert req["call"] == "set_can_ask"
    assert req["summary"] == f"Change who {await _name(app, oid, lead)} can ask"
    async with app.state.sessionmaker() as s:
        row = await s.get(TokenRequest, req["id"])
    assert (row.pin_json, row.payload_json) == ({"members": []}, {"member_ids": [b, a]})
    assert await _listed(app, oid, lead) == []
    r = await c.post(DECIDE.format(req["id"]), json={"approve": True})
    assert r.json()["status"] == "approved", r.json()
    assert [m["id"] for m in r.json()["result"]["members"]] == [b, a]
    assert await _listed(app, oid, lead) == [b, a]


async def test_can_ask_on_a_paused_employee_runs_at_once(app, client):
    _c, oid, lead, a, _b = await _team(app, status="paused")
    _t, plain = await _make(app, oid, permissions=["build"])
    r = await client.put(_can_ask(lead), json={"member_ids": [a]}, headers=_auth(plain))
    assert r.status_code == 200, r.text
    got = r.json()["members"]
    assert [m["id"] for m in got] == [a]
    assert set(got[0]) == {"id", "name", "kind", "ready"}
    assert await _listed(app, oid, lead) == [a]


async def test_a_changed_list_makes_the_can_ask_request_stale(app, client):
    c, oid, lead, a, b = await _team(app)
    _t, plain = await _make(app, oid, permissions=["build"])
    r = await client.put(_can_ask(lead), json={"member_ids": [a]}, headers=_auth(plain))
    rid = r.json()["request"]["id"]
    r = await c.put(f"/api/employees/{lead}/can-ask", json={"member_ids": [b]})
    assert r.status_code == 200, r.text
    r = await c.post(DECIDE.format(rid), json={"approve": True})
    assert r.json()["status"] == "stale"
    assert await _listed(app, oid, lead) == [b]


async def test_a_member_out_of_reach_is_not_found(app, client):
    _c, oid, lead, a, b = await _team(app)
    _t, plain = await _make(
        app, oid, permissions=["build"], all_agents=False, project_ids=[lead, a]
    )
    h = _auth(plain)
    r = await client.put(_can_ask(lead), json={"member_ids": [a, b]}, headers=h)
    assert r.status_code == 404 and r.json() == NOT_FOUND
    async with app.state.sessionmaker() as s:
        assert (await s.scalar(select(TokenRequest))) is None
    r = await client.put(_can_ask(lead), json={"member_ids": "x"}, headers=h)
    assert r.status_code == 422 and isinstance(r.json()["detail"], str)
    r = await client.put(_can_ask(lead), json={"member_ids": [lead]}, headers=h)
    assert r.status_code == 400 and r.json() == {"detail": "An AI employee can't ask itself."}
    r = await client.put(_can_ask(a), json={"member_ids": []}, headers=h)  # not an employee
    assert r.status_code == 404 and r.json() == {"detail": "That AI employee wasn't found."}
    async with app.state.sessionmaker() as s:
        assert (await s.scalar(select(TokenRequest))) is None


async def test_change_calls_need_build_and_reach(app, client, monkeypatch):
    _c, oid, pid, _v2, iid, _ids, _fr = await _reviewed(app, monkeypatch)
    _t, reader = await _make(app, oid, permissions=["read"])
    _t, elsewhere = await _make(app, oid, permissions=["build"], all_agents=False)
    for method, url, body in (
        ("POST", f"/v1/agents/{pid}/improvements", None),
        ("POST", _keep(pid, iid), None),
        ("POST", f"/v1/agents/{pid}/improvements/{iid}/discard", None),
        ("POST", _revert(pid), {"version": 1}),
        ("PUT", _can_ask(pid), {"member_ids": []}),
    ):
        r = await client.request(method, url, json=body, headers=_auth(reader))
        assert r.status_code == 403, (url, r.text)
        r = await client.request(method, url, json=body, headers=_auth(elsewhere))
        assert r.status_code == 404 and r.json() == NOT_FOUND, (url, r.text)


async def test_change_tools_over_mcp(running, client):
    app = running
    oid, _ = await _owner(app)
    async with app.state.sessionmaker() as db:
        owner = await db.get(User, oid)
        lead = await _member_employee(db, owner, "Lead")
        a = await _agent(db, owner, "chat", "running", "A")
        await db.commit()
    pid, _b1, _b2, _versions = await _two_versions_with_files(app, oid)
    _t, plain = await _make(app, oid, permissions=["build"])
    async with session(app, plain) as mcp:
        r = await mcp.call_tool("revert_version", {"agent_id": pid, "version": 1})
        assert not r.is_error, r.content
        assert r.structured_content == {"version": 1}
        r = await mcp.call_tool("set_can_ask", {"agent_id": lead, "member_ids": [a]})
        assert not r.is_error, r.content
        assert r.structured_content["request"]["call"] == "set_can_ask"
        r = await mcp.call_tool("keep_improvement", {"agent_id": pid, "improvement_id": "imp_x"})
        assert _error(r).endswith(": That improvement wasn't found.")
        r = await mcp.call_tool("discard_improvement", {"agent_id": "prj_x", "improvement_id": "x"})
        assert _error(r).endswith(": That agent wasn't found.")
        tools = {t.name for t in (await mcp.list_tools()).tools}
    assert {"start_improvement", "keep_improvement", "discard_improvement"} <= tools


# --- fix round 1 -------------------------------------------------------------------------

SAME = ({"a": True, "b": False, "c": False}, {"a": True, "b": False, "c": False})


async def test_a_keep_request_names_the_warnings_it_accepts(app, client, monkeypatch, deploys):
    c, oid, pid, v2, iid, _ids, _fr = await _reviewed(app, monkeypatch, SAME)
    await _deployed(app, pid, v2.build_id)
    _t, plain = await _make(app, oid, permissions=["build"])
    h = _auth(plain)
    r = await client.post(_keep(pid, iid), headers=h)  # warnings not accepted
    assert r.status_code == 409
    assert r.json()["detail"] == (
        "This proposal has warnings: it doesn't fix a failing test. Approve again to accept them."
    )
    r = await client.post(_keep(pid, iid), json={"accept_warnings": True}, headers=h)
    assert r.status_code == 202, r.text
    name = await _name(app, oid, pid)
    warning = gate.RULE_TEXT["gain"]
    assert r.json()["request"]["summary"] == (
        f"Keep the improvement to {name}, accepting: {warning}"
    )
    listed = (await c.get("/api/token-requests")).json()["requests"][0]
    assert listed["summary"].endswith(f"accepting: {warning}")
    assert listed["changes"] == [warning]
    r = await c.post(DECIDE.format(listed["id"]), json={"approve": True})
    assert r.json()["status"] == "approved", r.json()
    assert await _current(app, pid) == v2.number + 1


async def test_a_keep_without_warnings_shows_no_changes(app, client, monkeypatch, deploys):
    c, oid, pid, v2, iid, _ids, _fr = await _reviewed(app, monkeypatch)
    await _deployed(app, pid, v2.build_id)
    _t, plain = await _make(app, oid, permissions=["build"])
    r = await client.post(_keep(pid, iid), json={"accept_warnings": True}, headers=_auth(plain))
    assert r.status_code == 202, r.text
    listed = (await c.get("/api/token-requests")).json()["requests"][0]
    assert listed["summary"] == f"Keep the improvement to {await _name(app, oid, pid)}"
    assert listed["changes"] is None


async def test_a_stopped_agents_keep_runs_at_once(app, client, monkeypatch, deploys):
    _c, oid, pid, v2, iid, _ids, _fr = await _reviewed(app, monkeypatch)
    await _deployed(app, pid, v2.build_id, status="stopped")
    _t, plain = await _make(app, oid, permissions=["build"])
    r = await client.post(_keep(pid, iid), headers=_auth(plain))
    assert r.status_code == 200, r.text
    assert r.json()["version"] == v2.number + 1 and deploys == []


async def test_a_stopped_agents_revert_runs_at_once(app, client, deploys):
    _c, oid = await _login(app)
    pid, _b1, b2, _versions = await _two_versions_with_files(app, oid)
    await _deployed(app, pid, b2, status="stopped")
    _t, plain = await _make(app, oid, permissions=["build"])
    r = await client.post(_revert(pid), json={"version": 1}, headers=_auth(plain))
    assert r.status_code == 200, r.text
    assert r.json() == {"version": 1} and deploys == []


async def test_a_paused_employees_keep_is_a_request(app, client, monkeypatch):
    fake = FakeReplays({"a": True, "b": False}, {"a": True, "b": True})
    c, oid, employee, _stages = await _employee_setup(app, monkeypatch, fake)
    pid = employee.project_id
    body = await _improve_employee(c, pid)
    async with app.state.sessionmaker() as s:
        (await s.get(Employee, employee.id)).status = "paused"
        await s.commit()
    _t, plain = await _make(app, oid, permissions=["build"])
    r = await client.post(_keep(pid, body["id"]), headers=_auth(plain))
    assert r.status_code == 202, r.text
    assert r.json()["request"]["call"] == "keep_improvement"
    assert await _current(app, pid) == 1
