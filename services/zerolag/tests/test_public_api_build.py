"""Build from your own AI tool, plan 2 task 2: `/v1` start an agent and talk to its builder."""

# ruff: noqa: F401, F811

import asyncio

import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import select
from test_account_mcp import BUILD_TOOLS, _error, running, session
from test_builder_loop import QUESTION, Script, _msg, prd_input, text, tool
from test_generate_build import _login, _project
from test_memory_jobs import _owner
from test_outside_routes import _assert_public_headers, _auth
from test_outside_tasks import running_app, settings
from test_personal_tokens import _make

from zerolag.builder.models import BuilderTurn, Project
from zerolag.outside.models import PersonalToken, TokenEvent
from zerolag.outside.routes import _headers
from zerolag.public_api import routes_build

NOT_FOUND = {"detail": "That agent wasn't found."}
NO_TURN = {"detail": "That turn wasn't found."}
BAD_MESSAGE = {"detail": routes_build.BAD_MESSAGE}
NEEDS_BUILD = {"detail": "This token needs the build permission for that."}
TURN_FIELDS = {"id", "status", "reply", "question", "plan_version", "declined", "error"}


@pytest.fixture(autouse=True)
def _key(app):
    app.state.settings = app.state.settings.model_copy(
        update={"zerolag_secret_key": SecretStr(Fernet.generate_key().decode())}
    )


async def _until(client, h, url, *statuses):
    for _ in range(500):
        r = await client.get(url, headers=h)
        assert r.status_code == 200, r.text
        if r.json()["status"] in statuses:
            return r.json()
        await asyncio.sleep(0.01)
    raise AssertionError("the turn never ended")


async def _settled(client, plain, started):
    """Wait for a started turn to end (a turn left running holds the database at teardown)."""
    url = f"/v1/agents/{started['agent']['id']}/turns/{started['turn']['id']}"
    await _until(client, _auth(plain), url, "done", "failed")


async def test_start_agent_and_poll(app, client, upstream_mock):
    _c, oid = await _login(app)
    _t, plain = await _make(app, oid, permissions=["build"], all_agents=False)
    h = _auth(plain)
    Script(upstream_mock, _msg([text("Who will use it?"), tool("ask_question", QUESTION)]))
    r = await client.post("/v1/agents", json={"message": "An FAQ bot for my cafe"}, headers=h)
    assert r.status_code == 202, r.text
    _assert_public_headers(r)
    body = r.json()
    assert set(body) == {"agent", "turn"} and set(body["agent"]) == {"id"}
    assert set(body["turn"]) == TURN_FIELDS and body["turn"]["status"] in ("queued", "running")
    pid, turn_id = body["agent"]["id"], body["turn"]["id"]

    async with app.state.sessionmaker() as db:  # created as the Studio does
        project = await db.get(Project, pid)
        token = await db.scalar(select(PersonalToken).where(PersonalToken.owner_id == oid))
    assert (project.owner_id, project.kind, project.status) == (oid, "agent", "conversing")
    assert project.prompt == "An FAQ bot for my cafe" and project.title == "An FAQ bot for my cafe"
    assert token.project_ids == [pid]  # a started agent joins the token's reach

    done = await _until(client, h, f"/v1/agents/{pid}/turns/{turn_id}", "done", "failed")
    assert set(done) == TURN_FIELDS and done["status"] == "done" and done["error"] is None
    assert done["reply"] == ["Who will use it?"]
    assert done["question"]["text"] == "Who will use it?"
    assert done["plan_version"] is None and done["declined"] is False

    # the agent is in reach: listed and readable (a build token holds read too)
    r = await client.get("/v1/agents", headers=h)
    assert [a["id"] for a in r.json()["agents"]] == [pid]

    # talk to its builder
    Script(upstream_mock, _msg([tool("submit_prd", prd_input())]))
    r = await client.post(f"/v1/agents/{pid}/messages", json={"message": "Customers"}, headers=h)
    assert r.status_code == 202, r.text
    _assert_public_headers(r)
    assert set(r.json()) == TURN_FIELDS
    second = await _until(client, h, f"/v1/agents/{pid}/turns/{r.json()['id']}", "done", "failed")
    assert second["status"] == "done" and second["plan_version"] == 1


async def test_a_long_title_and_retitle(app, client, upstream_mock):
    _c, oid = await _login(app)
    _t, plain = await _make(app, oid, permissions=["build"])
    long = "x" * 100
    Script(upstream_mock, _msg([text("ok")], "end_turn"))
    r = await client.post("/v1/agents", json={"message": long}, headers=_auth(plain))
    assert r.status_code == 202
    await _settled(client, plain, r.json())
    async with app.state.sessionmaker() as db:
        project = await db.get(Project, r.json()["agent"]["id"])
    assert project.title == "x" * 57 + "..." and project.prompt == long


async def test_all_agents_token_keeps_its_reach(app, client, upstream_mock):
    _c, oid = await _login(app)
    t, plain = await _make(app, oid, permissions=["build"], all_agents=True)
    Script(upstream_mock, _msg([text("ok")], "end_turn"))
    r = await client.post("/v1/agents", json={"message": "A bot"}, headers=_auth(plain))
    assert r.status_code == 202
    await _settled(client, plain, r.json())
    async with app.state.sessionmaker() as db:
        assert (await db.get(PersonalToken, t.id)).project_ids == []


async def test_needs_build(app, client):
    _c, oid = await _login(app)
    pid = await _project(app, oid, status="ready")
    _t, plain = await _make(app, oid, permissions=["read"])
    h = _auth(plain)
    for r in (
        await client.post("/v1/agents", json={"message": "x"}, headers=h),
        await client.post(f"/v1/agents/{pid}/messages", json={"message": "x"}, headers=h),
        await client.get(f"/v1/agents/{pid}/turns/trn_x", headers=h),
    ):
        assert r.status_code == 403 and r.json() == NEEDS_BUILD, r.text


async def test_reach_and_not_found(app, client, upstream_mock):
    _c, oid = await _login(app)
    mine = await _project(app, oid, status="conversing")
    other = await _project(app, oid, status="conversing")
    _c2, other_owner = await _login(app)
    theirs = await _project(app, other_owner, status="conversing")
    _t, plain = await _make(app, oid, permissions=["build"], all_agents=False, project_ids=[mine])
    h = _auth(plain)
    for pid in (other, theirs, "prj_unknown"):
        r = await client.post(f"/v1/agents/{pid}/messages", json={"message": "x"}, headers=h)
        assert (r.status_code, r.json()) == (404, NOT_FOUND), pid
        r = await client.get(f"/v1/agents/{pid}/turns/trn_x", headers=h)
        assert (r.status_code, r.json()) == (404, NOT_FOUND), pid
    r = await client.get(f"/v1/agents/{mine}/turns/trn_unknown", headers=h)
    assert (r.status_code, r.json()) == (404, NO_TURN)
    # another token's turn (same agent) is not found either
    Script(upstream_mock, _msg([text("ok")], "end_turn"))
    r = await client.post(f"/v1/agents/{mine}/messages", json={"message": "hi"}, headers=h)
    turn_id = r.json()["id"]
    _t2, plain2 = await _make(app, oid, permissions=["build"], all_agents=False, project_ids=[mine])
    r = await client.get(f"/v1/agents/{mine}/turns/{turn_id}", headers=_auth(plain2))
    assert (r.status_code, r.json()) == (404, NO_TURN)
    await _until(client, h, f"/v1/agents/{mine}/turns/{turn_id}", "done", "failed")


async def test_bad_messages_are_422(app, client):
    _c, oid = await _login(app)
    pid = await _project(app, oid, status="conversing")
    _t, plain = await _make(app, oid, permissions=["build"])
    h = _auth(plain)
    bodies = [
        {"message": "x" * 8001},
        {"message": ""},
        {"message": "   "},
        {"message": 5},
        {},
        [],
    ]
    for body in bodies:
        for url in ("/v1/agents", f"/v1/agents/{pid}/messages"):
            r = await client.post(url, json=body, headers=h)
            assert (r.status_code, r.json()) == (422, BAD_MESSAGE), (url, body)
    r = await client.post("/v1/agents", content=b"not json", headers=h)
    assert (r.status_code, r.json()) == (422, BAD_MESSAGE)
    async with app.state.sessionmaker() as db:
        assert len((await db.scalars(select(Project))).all()) == 1  # nothing was started


async def test_busy_is_409_and_idempotency_header(app, client, upstream_mock):
    _c, oid = await _login(app)
    pid = await _project(app, oid, status="conversing")
    _t, plain = await _make(app, oid, permissions=["build"])
    h = _auth(plain)
    gate = asyncio.Event()
    import httpx

    async def slow(request):
        await gate.wait()
        return httpx.Response(200, json=_msg([text("ok")], "end_turn"))

    upstream_mock.client._transport = httpx.MockTransport(slow)
    first = await client.post(
        f"/v1/agents/{pid}/messages",
        json={"message": "a"},
        headers=h | {"Idempotency-Key": "k1"},
    )
    assert first.status_code == 202
    again = await client.post(
        f"/v1/agents/{pid}/messages",
        json={"message": "a"},
        headers=h | {"Idempotency-Key": "k1"},
    )
    assert again.status_code == 202 and again.json()["id"] == first.json()["id"]
    r = await client.post(f"/v1/agents/{pid}/messages", json={"message": "b"}, headers=h)
    assert (r.status_code, r.json()) == (409, {"detail": "The builder is busy with this agent."})
    gate.set()
    await _until(client, h, f"/v1/agents/{pid}/turns/{first.json()['id']}", "done", "failed")


async def test_events_are_recorded(app, client, upstream_mock):
    _c, oid = await _login(app)
    _t, plain = await _make(app, oid, permissions=["build"])
    Script(upstream_mock, _msg([text("ok")], "end_turn"))
    r = await client.post("/v1/agents", json={"message": "A bot"}, headers=_auth(plain))
    pid = r.json()["agent"]["id"]
    await _until(client, _auth(plain), f"/v1/agents/{pid}/turns/{r.json()['turn']['id']}", "done")
    async with app.state.sessionmaker() as db:
        events = list(await db.scalars(select(TokenEvent).order_by(TokenEvent.created_at)))
    assert [(e.call, e.outcome) for e in events][:1] == [("start_agent", "done")]
    assert events[0].project_id == pid


async def test_build_tools_follow_the_permission_and_equal_v1(running, client, upstream_mock):
    app = running
    app.state.settings = app.state.settings.model_copy(
        update={"zerolag_secret_key": SecretStr(Fernet.generate_key().decode())}
    )
    owner, _ = await _owner(app)
    _t, reader = await _make(app, owner, permissions=["read"])
    _t, builder = await _make(app, owner, permissions=["build"], all_agents=False)
    async with session(app, reader) as mcp:
        names = [t.name for t in (await mcp.list_tools()).tools]
        assert not set(BUILD_TOOLS) & set(names)
        r = await mcp.call_tool("start_agent", {"message": "A bot"})
        assert _error(r).endswith(": " + NEEDS_BUILD["detail"])
    Script(upstream_mock, _msg([text("ok")], "end_turn"), _msg([text("ok")], "end_turn"))
    async with session(app, builder) as mcp:
        names = [t.name for t in (await mcp.list_tools()).tools]
        assert set(BUILD_TOOLS) <= set(names)
        r = await mcp.call_tool("start_agent", {"message": "A bot"})
        assert not r.is_error, r.content
        started = r.structured_content
        assert set(started) == {"agent", "turn"} and set(started["turn"]) == TURN_FIELDS
        pid, turn_id = started["agent"]["id"], started["turn"]["id"]
        for _ in range(500):
            r = await mcp.call_tool("get_turn", {"agent_id": pid, "turn_id": turn_id})
            if r.structured_content["status"] == "done":
                break
            await asyncio.sleep(0.01)
        via_mcp = r.structured_content
        http = await client.get(f"/v1/agents/{pid}/turns/{turn_id}", headers=_auth(builder))
        assert http.json() == via_mcp
        r = await mcp.call_tool("send_builder_message", {"agent_id": pid, "message": "More"})
        assert not r.is_error and set(r.structured_content) == TURN_FIELDS
        for _ in range(500):
            last = await mcp.call_tool(
                "get_turn", {"agent_id": pid, "turn_id": r.structured_content["id"]}
            )
            if last.structured_content["status"] in ("done", "failed"):
                break
            await asyncio.sleep(0.01)
        r = await mcp.call_tool("send_builder_message", {"agent_id": pid, "message": ""})
        assert _error(r).endswith(": " + BAD_MESSAGE["detail"])
        r = await mcp.call_tool("get_turn", {"agent_id": "prj_x", "turn_id": turn_id})
        assert _error(r).endswith(": " + NOT_FOUND["detail"])


async def test_start_agent_idempotency_key(app, client, upstream_mock):
    _c, oid = await _login(app)
    _t, plain = await _make(app, oid, permissions=["build"], all_agents=False)
    h = _auth(plain) | {"Idempotency-Key": "k1"}
    Script(upstream_mock, _msg([text("ok")], "end_turn"))
    first = await client.post("/v1/agents", json={"message": "A bot"}, headers=h)
    again = await client.post("/v1/agents", json={"message": "A bot"}, headers=h)
    assert first.status_code == again.status_code == 202, again.text
    assert again.json()["agent"] == first.json()["agent"]
    assert again.json()["turn"]["id"] == first.json()["turn"]["id"]
    agent_id, turn_id = first.json()["agent"]["id"], first.json()["turn"]["id"]
    await _until(client, _auth(plain), f"/v1/agents/{agent_id}/turns/{turn_id}", "done", "failed")
    async with app.state.sessionmaker() as db:
        assert len((await db.scalars(select(Project))).all()) == 1
        token = await db.scalar(select(PersonalToken).where(PersonalToken.owner_id == oid))
        assert token.project_ids == [first.json()["agent"]["id"]]


async def test_start_agent_concurrent_duplicates_make_one_agent(app, client, upstream_mock):
    _c, oid = await _login(app)
    _t, plain = await _make(app, oid, permissions=["build"], all_agents=False)
    h = _auth(plain) | {"Idempotency-Key": "same"}
    Script(upstream_mock, _msg([text("ok")], "end_turn"))
    rs = await asyncio.gather(
        *[client.post("/v1/agents", json={"message": "A bot"}, headers=h) for _ in range(3)]
    )
    assert [r.status_code for r in rs] == [202, 202, 202], [r.text for r in rs]
    assert len({r.json()["agent"]["id"] for r in rs}) == 1
    assert len({r.json()["turn"]["id"] for r in rs}) == 1
    agent_id, turn_id = rs[0].json()["agent"]["id"], rs[0].json()["turn"]["id"]
    await _until(client, _auth(plain), f"/v1/agents/{agent_id}/turns/{turn_id}", "done", "failed")
    async with app.state.sessionmaker() as db:
        assert len((await db.scalars(select(Project))).all()) == 1
        assert len((await db.scalars(select(BuilderTurn))).all()) == 1
        token = await db.scalar(select(PersonalToken).where(PersonalToken.owner_id == oid))
        assert len(token.project_ids) == 1
