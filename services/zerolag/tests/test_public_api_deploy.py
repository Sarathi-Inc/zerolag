"""Build from your own AI tool, plan 3 task 1: deploy, take offline, pause and resume from a
token (`deploy`). With the token's confirmations on, deploying and taking offline become
requests the owner answers; with them off they run at once. Pausing and resuming an AI employee
are always direct. No answer ever carries the agent's key."""

# ruff: noqa: F401, F811

from sqlalchemy import select
from test_account_mcp import _error, running, session
from test_employees import _employee as _new_employee
from test_generate_build import _login
from test_memory_jobs import _owner
from test_outside_routes import _assert_public_headers, _auth
from test_outside_tasks import running_app, settings
from test_personal_tokens import _make
from test_runtime_deploy import _no_deploy_outlives_its_test, agents, settle_all
from test_versions import _two_versions_with_files

from zerolag.autonomy.models import DeployEvent
from zerolag.builder.models import Project
from zerolag.employees.models import Employee
from zerolag.handoffs import members
from zerolag.outside.models import TokenEvent, TokenRequest
from zerolag.runtime import deploy
from zerolag.runtime.models import AgentRuntime

DECIDE = "/api/token-requests/{}/decision"
NOT_FOUND = {"detail": "That agent wasn't found."}
NOT_AN_EMPLOYEE = {"detail": "Only an AI employee can be paused or resumed."}
NOT_DEPLOYED = {"detail": "This agent isn't deployed."}
NO_DEPLOYMENT = {
    "status": "none",
    "endpoints": None,
    "deployed_at": None,
    "version": None,
    "error": None,
}


def _url(pid: str, what: str) -> str:
    return f"/v1/agents/{pid}/{what}"


async def _name(app, oid: str, pid: str) -> str:
    async with app.state.sessionmaker() as s:
        return await members.name_of(s, oid, pid)


async def _status(app, pid: str) -> str | None:
    async with app.state.sessionmaker() as s:
        return await s.scalar(
            select(AgentRuntime.deployed_status).where(AgentRuntime.project_id == pid)
        )


async def _events(app, pid: str) -> list[tuple[int, str]]:
    async with app.state.sessionmaker() as s:
        rows = await s.scalars(select(DeployEvent).where(DeployEvent.project_id == pid))
        return [(e.version_number, e.actor) for e in rows]


async def _agent(app):
    """A built chat agent with two versions (v2 current), and its owner's Studio session."""
    c, oid = await _login(app)
    pid, _b1, _b2, (_v1, v2) = await _two_versions_with_files(app, oid)
    return c, oid, pid, v2.number


async def test_get_deployment_needs_only_read_and_names_no_key(app, client, agents):
    _c, oid, pid, v2 = await _agent(app)
    _t, reader = await _make(app, oid, permissions=["read"])
    r = await client.get(_url(pid, "deployment"), headers=_auth(reader))
    assert r.status_code == 200, r.text
    _assert_public_headers(r)
    assert r.json() == NO_DEPLOYMENT

    _t, deployer = await _make(app, oid, permissions=["deploy"], confirm_risky=False)
    r = await client.post(_url(pid, "deploy"), headers=_auth(deployer))
    assert r.status_code == 202, r.text
    await settle_all(app)
    r = await client.get(_url(pid, "deployment"), headers=_auth(reader))
    shown = r.json()
    assert set(shown) == {"status", "endpoints", "deployed_at", "version", "error"}
    assert shown["status"] == "running" and shown["version"] == v2 and shown["error"] is None
    assert set(shown["endpoints"]) == {"rest", "mcp", "a2a_card", "a2a"}
    assert shown["deployed_at"].endswith("Z")
    assert "zla_" not in r.text


async def test_deploy_with_confirmations_off_runs_at_once_as_the_token(app, client, agents):
    _c, oid, pid, v2 = await _agent(app)
    _t, plain = await _make(app, oid, permissions=["deploy"], confirm_risky=False)
    r = await client.post(_url(pid, "deploy"), headers=_auth(plain))
    assert r.status_code == 202, r.text
    _assert_public_headers(r)
    assert r.json() == {"status": "deploying"}
    await settle_all(app)
    assert await _status(app, pid) == "running"
    assert await _events(app, pid) == [(v2, "token")]
    async with app.state.sessionmaker() as s:
        event = await s.scalar(select(TokenEvent))
        assert await s.scalar(select(TokenRequest)) is None
    assert (event.call, event.outcome, event.project_id) == ("deploy_agent", "done", pid)


async def test_deploy_with_confirmations_on_is_a_request_and_approving_deploys(app, client, agents):
    c, oid, pid, v2 = await _agent(app)
    _t, plain = await _make(app, oid, permissions=["deploy"])
    r = await client.post(_url(pid, "deploy"), headers=_auth(plain))
    assert r.status_code == 202, r.text
    req = r.json()["request"]
    assert req["call"] == "deploy_agent" and req["status"] == "pending"
    assert req["summary"] == f"Deploy {await _name(app, oid, pid)} version {v2}"
    async with app.state.sessionmaker() as s:
        row = await s.get(TokenRequest, req["id"])
    assert (row.pin_json, row.payload_json) == ({"version": v2}, {})
    assert await _status(app, pid) is None

    r = await c.post(DECIDE.format(req["id"]), json={"approve": True})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "approved", r.json()
    assert r.json()["result"] == {"status": "deploying"}
    await settle_all(app)
    assert await _status(app, pid) == "running"
    assert await _events(app, pid) == [(v2, "owner")]  # the owner approved it
    for shown in (
        await client.get(f"/v1/requests/{req['id']}", headers=_auth(plain)),
        await c.get("/api/token-requests"),
    ):
        assert shown.status_code == 200, shown.text
        assert "zla_" not in shown.text


async def test_a_newer_version_first_makes_the_deploy_request_stale(app, client, agents):
    c, oid, pid, _v2 = await _agent(app)
    _t, plain = await _make(app, oid, permissions=["deploy"])
    rid = (await client.post(_url(pid, "deploy"), headers=_auth(plain))).json()["request"]["id"]
    r = await c.post(f"/api/projects/{pid}/changes/revert", json={"version": 1})
    assert r.status_code == 200, r.text
    assert (await c.get("/api/token-requests")).json()["requests"][0]["stale"] is True
    r = await c.post(DECIDE.format(rid), json={"approve": True})
    assert r.json()["status"] == "stale"
    assert await _status(app, pid) is None


async def test_undeploy_with_confirmations_off_runs_at_once(app, client, agents):
    _c, oid, pid, _v2 = await _agent(app)
    _t, plain = await _make(app, oid, permissions=["deploy"], confirm_risky=False)
    r = await client.post(_url(pid, "undeploy"), headers=_auth(plain))
    assert r.status_code == 409 and r.json() == NOT_DEPLOYED
    await client.post(_url(pid, "deploy"), headers=_auth(plain))
    await settle_all(app)
    r = await client.post(_url(pid, "undeploy"), headers=_auth(plain))
    assert r.status_code == 200, r.text
    _assert_public_headers(r)
    assert r.json() == {"status": "stopped"}
    assert await _status(app, pid) == "stopped"


async def test_undeploy_with_confirmations_on_is_a_request(app, client, agents):
    c, oid, pid, v2 = await _agent(app)
    _t, direct = await _make(app, oid, permissions=["deploy"], confirm_risky=False)
    await client.post(_url(pid, "deploy"), headers=_auth(direct))
    await settle_all(app)
    _t, plain = await _make(app, oid, permissions=["deploy"])
    r = await client.post(_url(pid, "undeploy"), headers=_auth(plain))
    assert r.status_code == 202, r.text
    req = r.json()["request"]
    assert req["call"] == "undeploy_agent"
    assert req["summary"] == f"Take {await _name(app, oid, pid)} offline"
    async with app.state.sessionmaker() as s:
        row = await s.get(TokenRequest, req["id"])
    assert row.pin_json == {"version": v2}
    assert await _status(app, pid) == "running"

    r = await c.post(DECIDE.format(req["id"]), json={"approve": True})
    assert r.json()["status"] == "approved", r.json()
    assert r.json()["result"] == {"status": "stopped"}
    assert await _status(app, pid) == "stopped"


async def test_a_redeployed_version_makes_the_undeploy_request_stale(app, client, agents):
    c, oid, pid, _v2 = await _agent(app)
    _t, direct = await _make(app, oid, permissions=["deploy"], confirm_risky=False)
    await client.post(_url(pid, "deploy"), headers=_auth(direct))
    await settle_all(app)
    _t, plain = await _make(app, oid, permissions=["deploy"])
    rid = (await client.post(_url(pid, "undeploy"), headers=_auth(plain))).json()["request"]["id"]
    r = await c.post(f"/api/projects/{pid}/changes/revert", json={"version": 1})
    assert r.status_code == 200, r.text  # a deployed agent's revert redeploys version 1
    await settle_all(app)
    r = await c.post(DECIDE.format(rid), json={"approve": True})
    assert r.json()["status"] == "stale"
    assert await _status(app, pid) == "running"


async def test_pause_and_resume_are_direct_even_with_confirmations_on(app, client):
    _c, oid = await _login(app)
    employee = await _new_employee(app, oid)
    pid = employee.project_id
    _t, plain = await _make(app, oid, permissions=["deploy"])
    r = await client.post(_url(pid, "pause"), headers=_auth(plain))
    assert r.status_code == 200, r.text
    _assert_public_headers(r)
    assert r.json() == {"status": "paused"}
    async with app.state.sessionmaker() as s:
        assert (await s.get(Employee, employee.id)).status == "paused"
    r = await client.post(_url(pid, "resume"), headers=_auth(plain))
    assert r.status_code == 200 and r.json() == {"status": "active"}
    async with app.state.sessionmaker() as s:
        assert (await s.get(Employee, employee.id)).status == "active"
        assert await s.scalar(select(TokenRequest)) is None


async def test_pause_on_an_agent_that_isnt_an_employee_is_refused(app, client):
    _c, oid, pid, _v2 = await _agent(app)
    _t, plain = await _make(app, oid, permissions=["deploy"])
    for what in ("pause", "resume"):
        r = await client.post(_url(pid, what), headers=_auth(plain))
        assert r.status_code == 409 and r.json() == NOT_AN_EMPLOYEE


async def test_deploying_an_employee_or_an_unbuilt_agent_is_refused(app, client):
    _c, oid = await _login(app)
    employee = await _new_employee(app, oid)
    _t, plain = await _make(app, oid, permissions=["deploy"])
    r = await client.post(_url(employee.project_id, "deploy"), headers=_auth(plain))
    assert r.status_code == 409
    assert r.json() == {"detail": "An AI employee is always on: pause or resume it instead."}
    _c, oid, pid, _v2 = await _agent(app)
    _t, plain = await _make(app, oid, permissions=["deploy"])
    async with app.state.sessionmaker() as s:
        (await s.get(Project, pid)).status = "building"
        await s.commit()
    r = await client.post(_url(pid, "deploy"), headers=_auth(plain))
    assert r.status_code == 409 and r.json() == {"detail": deploy.NOT_READY_MESSAGE}
    async with app.state.sessionmaker() as s:
        assert await s.scalar(select(TokenRequest)) is None


async def test_deploy_calls_need_deploy_and_reach(app, client):
    _c, oid, pid, _v2 = await _agent(app)
    _t, builder = await _make(app, oid, permissions=["build"])
    _t, elsewhere = await _make(app, oid, permissions=["deploy"], all_agents=False)
    for what in ("deploy", "undeploy", "pause", "resume"):
        r = await client.post(_url(pid, what), headers=_auth(builder))
        assert r.status_code == 403, (what, r.text)
        assert r.json() == {"detail": "This token needs the deploy permission for that."}
        r = await client.post(_url(pid, what), headers=_auth(elsewhere))
        assert r.status_code == 404 and r.json() == NOT_FOUND, (what, r.text)
    _t, use_only = await _make(app, oid, permissions=["use"])
    r = await client.get(_url(pid, "deployment"), headers=_auth(use_only))
    assert r.status_code == 403
    r = await client.get(_url(pid, "deployment"), headers=_auth(elsewhere))
    assert r.status_code == 404 and r.json() == NOT_FOUND


async def test_deploy_is_offered_when_making_a_token(app, client):
    c, _oid = await _login(app)
    body = {"name": "Deployer", "permissions": ["deploy"], "all_agents": True}
    r = await c.post("/api/personal-tokens", json=body)
    assert r.status_code == 201, r.text
    assert r.json()["token"]["permissions"] == ["read", "deploy"]


async def test_deploy_tools_over_mcp(running, client):
    app = running
    oid, _ = await _owner(app)
    employee = await _new_employee(app, oid)
    pid, _b1, _b2, _versions = await _two_versions_with_files(app, oid)
    _t, plain = await _make(app, oid, permissions=["deploy"])
    async with session(app, plain) as mcp:
        tools = {t.name for t in (await mcp.list_tools()).tools}
        assert {
            "get_deployment",
            "deploy_agent",
            "undeploy_agent",
            "pause_employee",
            "resume_employee",
        } <= tools
        r = await mcp.call_tool("get_deployment", {"agent_id": pid})
        assert not r.is_error, r.content
        assert r.structured_content == NO_DEPLOYMENT
        r = await mcp.call_tool("deploy_agent", {"agent_id": pid})
        assert not r.is_error, r.content
        assert r.structured_content["request"]["call"] == "deploy_agent"
        r = await mcp.call_tool("undeploy_agent", {"agent_id": pid})
        assert _error(r).endswith(": This agent isn't deployed.")
        r = await mcp.call_tool("pause_employee", {"agent_id": employee.project_id})
        assert not r.is_error, r.content
        assert r.structured_content == {"status": "paused"}
        r = await mcp.call_tool("resume_employee", {"agent_id": employee.project_id})
        assert r.structured_content == {"status": "active"}
        r = await mcp.call_tool("pause_employee", {"agent_id": "prj_x"})
        assert _error(r).endswith(": That agent wasn't found.")
    _t, reader = await _make(app, oid, permissions=["read"])
    async with session(app, reader) as mcp:
        tools = {t.name for t in (await mcp.list_tools()).tools}
    assert "get_deployment" in tools and "deploy_agent" not in tools
