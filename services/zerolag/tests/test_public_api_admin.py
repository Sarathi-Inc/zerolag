"""Build from your own AI tool, plan 3 task 4: a token with `admin` asks to connect an app for an
agent (always a request the signed-in owner completes on the Connections page: no key ever
passes through a token) and changes an agent's autonomy (raising it to Earned waits for the
owner when the token's confirmations are on; lowering it is direct)."""

# ruff: noqa: F401, F811

import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import select
from test_account_mcp import _error, running, session
from test_generate_build import _login, _project
from test_outside_routes import _assert_public_headers, _auth
from test_outside_tasks import running_app, settings
from test_personal_tokens import _make

from zerolag.autonomy.models import AgentAutonomy
from zerolag.builder.models import PrdVersion
from zerolag.connections.fake import FakeProvider
from zerolag.connections.models import Connection
from zerolag.connections.provider import AppInfo
from zerolag.handoffs import members
from zerolag.outside.models import TokenEvent, TokenRequest

DECIDE = "/api/token-requests/{}/decision"
KEYS_HERE = {"detail": "Keys are entered in Zerolag, never sent here."}
NOT_PUBLIC = {"detail": "That address isn't public, so Zerolag won't open it."}
NEEDS_ADMIN = {"detail": "This token needs the admin permission for that."}
NOT_FOUND = {"detail": "That agent wasn't found."}


@pytest.fixture(autouse=True)
def _key(app):
    app.state.settings = app.state.settings.model_copy(
        update={"zerolag_secret_key": SecretStr(Fernet.generate_key().decode())}
    )


@pytest.fixture(autouse=True)
def fake(app) -> FakeProvider:
    f = FakeProvider()
    f.apps = [AppInfo("gmail", "Gmail"), AppInfo("slack", "Slack")]
    app.state.connection_providers = {"composio": f}
    return f


def _connect(pid: str) -> str:
    return f"/v1/agents/{pid}/connections/requests"


def _autonomy(pid: str) -> str:
    return f"/v1/agents/{pid}/autonomy"


async def _setup(app, **token_over):
    """The owner's Studio session, a ready chat agent, and an `admin` token's headers."""
    c, oid = await _login(app)
    pid = await _project(app, oid, status="ready")
    _t, plain = await _make(app, oid, **{"permissions": ["admin"], **token_over})
    return c, oid, pid, _auth(plain)


async def _name(app, oid: str, pid: str) -> str:
    async with app.state.sessionmaker() as s:
        return await members.name_of(s, oid, pid)


async def _connection(the_app, oid: str, **over) -> str:
    fields = {"provider": "composio", "app": "gmail", "label": "Gmail", "status": "active"}
    async with the_app.state.sessionmaker() as s:
        row = Connection(owner_id=oid, **{**fields, **over})
        s.add(row)
        await s.commit()
        return row.id


async def _requests(app) -> list[TokenRequest]:
    async with app.state.sessionmaker() as s:
        return list(await s.scalars(select(TokenRequest)))


async def _mode(app, pid: str) -> str | None:
    async with app.state.sessionmaker() as s:
        return await s.scalar(select(AgentAutonomy.mode).where(AgentAutonomy.project_id == pid))


# --- connection requests -----------------------------------------------------------------


async def test_a_catalogue_app_is_always_a_request_with_a_link(app, client):
    _c, oid, pid, h = await _setup(app, confirm_risky=False)  # a request even so
    r = await client.post(_connect(pid), headers=h, json={"app": "gmail"})
    assert r.status_code == 202, r.text
    _assert_public_headers(r)
    body = r.json()
    req = body["request"]
    assert (req["call"], req["status"]) == ("request_connection", "pending")
    assert req["summary"] == f"Connect Gmail for {await _name(app, oid, pid)}"
    studio = app.state.settings.studio_base_url.rstrip("/")
    assert body["link"] == f"{studio}/connections?request={req['id']}"
    (row,) = await _requests(app)
    assert row.payload_json == {"app": "gmail"}
    async with app.state.sessionmaker() as s:
        assert await s.scalar(select(Connection)) is None  # nothing connected yet
        event = await s.scalar(select(TokenEvent))
    assert (event.call, event.outcome, event.project_id) == ("request_connection", "requested", pid)


async def test_an_app_outside_the_catalogue_is_refused(app, client):
    _c, _oid, pid, h = await _setup(app)
    r = await client.post(_connect(pid), headers=h, json={"app": "nosuchapp"})
    assert r.status_code == 422
    assert r.json() == {"detail": "That app isn't in the catalogue."}
    app.state.connection_providers = {}
    r = await client.post(_connect(pid), headers=h, json={"app": "gmail"})
    assert r.status_code == 409
    assert r.json() == {"detail": "App connections aren't set up on this Zerolag."}
    assert await _requests(app) == []


async def test_a_custom_app_is_a_request_named_by_its_label(app, client):
    _c, oid, pid, h = await _setup(app)
    body = {"kind": "http", "label": " Billing API ", "address": "https://billing.example.com/v2"}
    r = await client.post(_connect(pid), headers=h, json=body)
    assert r.status_code == 202, r.text
    req = r.json()["request"]
    assert req["summary"] == f"Add Billing API for {await _name(app, oid, pid)}"
    (row,) = await _requests(app)
    assert row.payload_json == {
        "kind": "http",
        "label": "Billing API",
        "address": "https://billing.example.com/v2",
    }


@pytest.mark.parametrize(
    "extra",
    [
        {"secret": "sk-live-123"},
        {"key": "sk-live-123"},
        {"auth": "sk-live-123"},
        {"token": "sk-live-123"},
        {"Secret": "sk-live-123"},
        {"Token": "sk-live-123"},
        {"api_key": "sk-live-123"},
        {"apiKey": "sk-live-123"},
        {"password": "sk-live-123"},
        {"credentials": {"value": "sk-live-123"}},
        {"headers": {"Authorization": "Bearer sk-live-123"}},
    ],
)
async def test_a_key_is_never_sent_through_a_token(app, client, extra):
    _c, _oid, pid, h = await _setup(app)
    custom = {"kind": "mcp", "label": "Docs", "address": "https://docs.example.com/mcp"}
    for body in ({**custom, **extra}, {"app": "gmail", **extra}):
        r = await client.post(_connect(pid), headers=h, json=body)
        assert r.status_code == 422, r.text
        assert r.json() == KEYS_HERE
        assert "sk-live-123" not in r.text
    assert await _requests(app) == []


@pytest.mark.parametrize(
    "address",
    [
        "https://api.example.com/v1?api_key=sk-live-123",
        "https://api.example.com/v1?page=2&ACCESS_TOKEN=sk-live-123",
        "https://api.example.com/v1?Authorization=sk-live-123",
        "https://me:sk-live-123@api.example.com/v1",
        "https://sk-live-123@api.example.com/v1",
    ],
)
async def test_a_key_in_the_address_is_refused(app, client, address):
    _c, _oid, pid, h = await _setup(app)
    body = {"kind": "http", "label": "Billing", "address": address}
    r = await client.post(_connect(pid), headers=h, json=body)
    assert r.status_code == 422, r.text
    assert r.json() == KEYS_HERE
    assert "sk-live-123" not in r.text
    assert await _requests(app) == []


async def test_an_address_with_a_plain_query_is_fine(app, client):
    _c, _oid, pid, h = await _setup(app)
    body = {"kind": "http", "label": "Billing", "address": "https://api.example.com/v1?page=2"}
    r = await client.post(_connect(pid), headers=h, json=body)
    assert r.status_code == 202, r.text


@pytest.mark.parametrize(
    "address", ["http://10.0.0.1/api", "http://localhost:8080", "http://127.0.0.1", "ftp://a.com"]
)
async def test_a_private_address_is_refused_before_any_request(app, client, address):
    _c, _oid, pid, h = await _setup(app)
    body = {"kind": "http", "label": "Inside", "address": address}
    r = await client.post(_connect(pid), headers=h, json=body)
    assert r.status_code == 422, r.text
    assert r.json() == NOT_PUBLIC
    assert await _requests(app) == []


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"app": ""},
        {"app": 3},
        {"app": "gmail", "kind": "http"},
        {"app": "gmail", "label": "Mail"},
        {"app": "gmail", "address": "https://x.example.com"},
        {"app": "gmail", "colour": "blue"},
        {"kind": "http", "label": "X", "address": "https://x.example.com", "notes": "hi"},
        {"kind": "ftp", "label": "X", "address": "https://x.example.com"},
        {"kind": "http", "label": "", "address": "https://x.example.com"},
        {"kind": "http", "label": "X" * 81, "address": "https://x.example.com"},
        {"kind": "http", "label": "X"},
    ],
)
async def test_a_bad_body_is_a_sentence(app, client, body):
    _c, _oid, pid, h = await _setup(app)
    r = await client.post(_connect(pid), headers=h, json=body)
    assert r.status_code == 422, r.text
    assert r.json()["detail"].startswith("Send ")
    assert await _requests(app) == []


async def test_completing_with_the_matching_connection_approves(app, client):
    c, oid, pid, h = await _setup(app)
    rid = (await client.post(_connect(pid), headers=h, json={"app": "gmail"})).json()["request"]
    con = await _connection(app, oid)
    r = await c.post(DECIDE.format(rid["id"]), json={"approve": True, "connection_id": con})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "approved", r.json()
    assert r.json()["result"] == {"connection": {"id": con, "app": "gmail", "name": "Gmail"}}
    r = await client.get(f"/v1/requests/{rid['id']}", headers=h)
    assert r.json()["result"] == {"connection": {"id": con, "app": "gmail", "name": "Gmail"}}
    r = await client.get("/v1/connections", headers=h)  # admin includes reading
    assert r.status_code == 200, r.text
    assert {"id": con, "app": "gmail", "name": "Gmail", "status": "active"} in r.json()[
        "connections"
    ]


async def test_completing_a_custom_request_matches_its_kind_and_label(app, client):
    c, oid, pid, h = await _setup(app)
    body = {"kind": "mcp", "label": "Docs Search", "address": "https://docs.example.com/mcp"}
    first = (await client.post(_connect(pid), headers=h, json=body)).json()["request"]["id"]
    http = await _connection(
        app, oid, provider="http", app="custom-docs-search", label="Docs Search"
    )
    r = await c.post(DECIDE.format(first), json={"approve": True, "connection_id": http})
    assert r.json()["status"] == "failed"
    assert r.json()["error"] == "That connection is for another app. Choose the one this asks for."
    second = (await client.post(_connect(pid), headers=h, json=body)).json()["request"]["id"]
    assert second != first  # the first one no longer waits
    mcp = await _connection(
        app, oid, provider="mcp", app="custom-docs-search-2", label="docs search"
    )
    r = await c.post(DECIDE.format(second), json={"approve": True, "connection_id": mcp})
    assert r.json()["status"] == "approved", r.json()
    assert r.json()["result"] == {
        "connection": {"id": mcp, "app": "custom-docs-search-2", "name": "docs search"}
    }


async def test_an_app_already_connected_is_reported_not_asked_again(app, client):
    _c, oid, pid, h = await _setup(app)
    con = await _connection(app, oid)
    await _connection(app, oid, app="slack", label="Slack", status="pending")
    r = await client.post(_connect(pid), headers=h, json={"app": "gmail"})
    assert r.status_code == 200, r.text
    assert r.json() == {
        "connected": {"id": con, "app": "gmail", "name": "Gmail"},
        "message": "Gmail is already connected. All your agents can use it.",
    }
    r = await client.post(_connect(pid), headers=h, json={"app": "slack"})  # not ready: asked
    assert r.status_code == 202, r.text
    body = {"kind": "mcp", "label": "Docs Search", "address": "https://docs.example.com/mcp"}
    mcp = await _connection(app, oid, provider="mcp", app="custom-docs-search", label="docs search")
    r = await client.post(_connect(pid), headers=h, json=body)
    assert r.status_code == 200, r.text
    assert r.json()["connected"]["id"] == mcp
    assert [row.payload_json for row in await _requests(app)] == [{"app": "slack"}]


async def test_a_second_ask_for_the_same_app_gets_the_waiting_request(app, client):
    c, oid, pid, h = await _setup(app)
    other = await _project(app, oid, status="ready")
    first = (await client.post(_connect(pid), headers=h, json={"app": "gmail"})).json()
    r = await client.post(_connect(other), headers=h, json={"app": "Gmail "})  # another agent
    assert r.status_code == 202, r.text
    assert r.json()["request"]["id"] == first["request"]["id"]
    assert r.json()["already_asked"] is True
    assert r.json()["link"] == first["link"]
    r = await client.post(_connect(pid), headers=h, json={"app": "slack"})  # another app
    assert r.json()["request"]["id"] != first["request"]["id"]
    body = {"kind": "http", "label": "Billing", "address": "https://billing.example.com"}
    one = (await client.post(_connect(pid), headers=h, json=body)).json()["request"]["id"]
    again = {**body, "label": " billing "}
    assert (await client.post(_connect(pid), headers=h, json=again)).json()["request"]["id"] == one
    as_mcp = {**body, "kind": "mcp"}
    assert (await client.post(_connect(pid), headers=h, json=as_mcp)).json()["request"]["id"] != one
    _t, plain = await _make(app, oid, permissions=["admin"])  # another token asks its own
    r = await client.post(_connect(pid), headers=_auth(plain), json={"app": "gmail"})
    assert r.json()["request"]["id"] != first["request"]["id"]
    r = await c.post(DECIDE.format(first["request"]["id"]), json={"approve": False})
    assert r.status_code == 200, r.text
    r = await client.post(_connect(pid), headers=h, json={"app": "gmail"})  # declined: asks anew
    assert r.json()["request"]["id"] != first["request"]["id"]
    assert len(await _requests(app)) == 6


async def test_completing_with_any_other_connection_fails_with_a_sentence(app, client):
    c, oid, pid, h = await _setup(app)
    _c2, other = await _login(app)
    cases = {
        await _connection(app, oid, app="slack", label="Slack"): (
            "That connection is for another app. Choose the one this asks for."
        ),
        await _connection(app, other): "That connection isn't yours or no longer exists.",
        await _connection(app, oid, status="pending"): (
            "That connection isn't ready yet. Finish connecting it, then try again."
        ),
        None: "Choose the connection you made for this request.",
        "con_nope": "That connection isn't yours or no longer exists.",
    }
    for con, sentence in cases.items():
        rid = (await client.post(_connect(pid), headers=h, json={"app": "gmail"})).json()
        answer = {"approve": True} if con is None else {"approve": True, "connection_id": con}
        r = await c.post(DECIDE.format(rid["request"]["id"]), json=answer)
        assert r.status_code == 200, r.text
        assert (r.json()["status"], r.json()["error"]) == ("failed", sentence), con
        assert r.json()["result"] is None


async def test_a_stored_answer_cant_stand_in_for_the_owners(app, client):
    c, oid, pid, h = await _setup(app)
    rid = (await client.post(_connect(pid), headers=h, json={"app": "gmail"})).json()
    con = await _connection(app, oid)
    async with app.state.sessionmaker() as s:  # as if the token had stored a choice
        row = await s.get(TokenRequest, rid["request"]["id"])
        row.payload_json = {**row.payload_json, "owner_answer": {"connection_id": con}}
        await s.commit()
    r = await c.post(DECIDE.format(rid["request"]["id"]), json={"approve": True})
    assert (r.json()["status"], r.json()["error"]) == (
        "failed",
        "Choose the connection you made for this request.",
    )


async def test_a_connection_id_only_answers_a_connection_request(app, client):
    c, oid, pid, h = await _setup(app)
    await client.put(_autonomy(pid), headers=h, json={"mode": "suggest"})
    rid = (await client.put(_autonomy(pid), headers=h, json={"mode": "earned"})).json()
    con = await _connection(app, oid)
    answer = {"approve": True, "connection_id": con}
    r = await c.post(DECIDE.format(rid["request"]["id"]), json=answer)
    assert r.status_code == 422, r.text
    assert r.json() == {"detail": "Only a request to connect an app takes a connection."}
    (row,) = await _requests(app)
    assert row.status == "pending"
    assert await _mode(app, pid) == "suggest"
    r = await c.post(DECIDE.format("tkr_nope"), json=answer)
    assert r.status_code == 404  # not the owner's: as without a connection


async def test_a_token_can_never_answer_its_own_connection_request(app, client):
    _c, oid, pid, h = await _setup(app)
    rid = (await client.post(_connect(pid), headers=h, json={"app": "gmail"})).json()
    con = await _connection(app, oid)
    r = await client.post(
        DECIDE.format(rid["request"]["id"]), headers=h, json={"approve": True, "connection_id": con}
    )
    assert r.status_code == 403
    (row,) = await _requests(app)
    assert row.status == "pending"


# --- autonomy ----------------------------------------------------------------------------


async def test_lowering_autonomy_is_direct(app, client):
    _c, _oid, pid, h = await _setup(app)  # confirmations on
    for mode in ("suggest", "off"):
        r = await client.put(_autonomy(pid), headers=h, json={"mode": mode})
        assert r.status_code == 200, r.text
        _assert_public_headers(r)
        assert r.json() == {"mode": mode, "level": "suggest"}
        assert await _mode(app, pid) == mode
    assert await _requests(app) == []


async def test_raising_autonomy_with_confirmations_on_is_a_request(app, client):
    c, oid, pid, h = await _setup(app)
    await client.put(_autonomy(pid), headers=h, json={"mode": "suggest"})
    r = await client.put(_autonomy(pid), headers=h, json={"mode": "earned"})
    assert r.status_code == 202, r.text
    req = r.json()["request"]
    assert (req["call"], req["status"]) == ("set_autonomy", "pending")
    assert req["summary"] == f"Let {await _name(app, oid, pid)} release improvements by itself"
    (row,) = await _requests(app)
    assert (row.pin_json, row.payload_json) == ({"mode": "suggest"}, {"mode": "earned"})
    assert await _mode(app, pid) == "suggest"

    r = await c.post(DECIDE.format(req["id"]), json={"approve": True})
    assert r.json()["status"] == "approved", r.json()
    assert r.json()["result"] == {"mode": "earned"}
    assert await _mode(app, pid) == "earned"


async def test_an_autonomy_request_goes_stale_when_the_mode_moves(app, client):
    c, _oid, pid, h = await _setup(app)
    await client.put(_autonomy(pid), headers=h, json={"mode": "suggest"})
    rid = (await client.put(_autonomy(pid), headers=h, json={"mode": "earned"})).json()
    r = await c.put(f"/api/projects/{pid}/autonomy", json={"mode": "off"})
    assert r.status_code == 200, r.text
    r = await c.post(DECIDE.format(rid["request"]["id"]), json={"approve": True})
    assert r.json()["status"] == "stale"
    assert await _mode(app, pid) == "off"


async def test_raising_autonomy_with_confirmations_off_is_direct(app, client):
    _c, _oid, pid, h = await _setup(app, confirm_risky=False)
    await client.put(_autonomy(pid), headers=h, json={"mode": "off"})
    r = await client.put(_autonomy(pid), headers=h, json={"mode": "earned"})
    assert r.status_code == 200, r.text
    assert r.json() == {"mode": "earned", "level": "suggest"}
    assert await _mode(app, pid) == "earned"
    assert await _requests(app) == []


async def test_autonomy_refuses_a_bad_mode_and_a_task_agent(app, client):
    _c, oid, pid, h = await _setup(app)
    for body in ({}, {"mode": "automatic"}, {"mode": 1}):
        r = await client.put(_autonomy(pid), headers=h, json=body)
        assert r.status_code == 422, r.text
        assert r.json()["detail"].startswith("Send ")
    task = await _project(app, oid, status="ready")
    async with app.state.sessionmaker() as s:  # a long-running agent's plan
        row = await s.scalar(select(PrdVersion).where(PrdVersion.project_id == task))
        row.data = {**row.data, "template": "task"}
        await s.commit()
    for mode in ("earned", "off"):
        r = await client.put(_autonomy(task), headers=h, json={"mode": mode})
        assert r.status_code == 409
        assert r.json() == {"detail": "Long-running agents don't improve themselves yet."}
    assert await _requests(app) == []


# --- permission and reach ----------------------------------------------------------------


async def test_admin_is_needed_and_reach_holds(app, client):
    _c, oid, pid, _h = await _setup(app)
    _t, other = await _make(app, oid, permissions=["build", "deploy"])
    for r in (
        await client.post(_connect(pid), headers=_auth(other), json={"app": "gmail"}),
        await client.put(_autonomy(pid), headers=_auth(other), json={"mode": "off"}),
    ):
        assert r.status_code == 403
        assert r.json() == NEEDS_ADMIN
    elsewhere = await _project(app, oid, status="ready")
    _t, narrow = await _make(app, oid, permissions=["admin"], all_agents=False, project_ids=[pid])
    for r in (
        await client.post(_connect(elsewhere), headers=_auth(narrow), json={"app": "gmail"}),
        await client.put(_autonomy(elsewhere), headers=_auth(narrow), json={"mode": "off"}),
    ):
        assert r.status_code == 404
        assert r.json() == NOT_FOUND
    assert await _requests(app) == []


async def test_the_studio_offers_admin(app):
    c, _oid = await _login(app)
    r = await c.post(
        "/api/personal-tokens",
        json={"name": "Laptop", "permissions": ["admin"], "all_agents": True, "project_ids": []},
    )
    assert r.status_code == 201, r.text
    assert r.json()["token"]["permissions"] == ["read", "admin"]


# --- MCP ---------------------------------------------------------------------------------


async def test_admin_tools_over_mcp(running, client):
    app = running
    app.state.connection_providers = {"composio": FakeProvider()}
    app.state.connection_providers["composio"].apps = [AppInfo("gmail", "Gmail")]
    _c, oid = await _login(app)
    pid = await _project(app, oid, status="ready")
    _t, plain = await _make(app, oid, permissions=["admin"])
    async with session(app, plain) as mcp:
        tools = {t.name for t in (await mcp.list_tools()).tools}
        assert {"request_connection", "set_autonomy"} <= tools
        r = await mcp.call_tool("request_connection", {"agent_id": pid, "app": "gmail"})
        assert not r.is_error, r.content
        req = r.structured_content["request"]
        assert req["call"] == "request_connection"
        assert r.structured_content["link"].endswith(f"/connections?request={req['id']}")
        body = {"agent_id": pid, "kind": "http", "label": "In", "address": "http://10.0.0.1"}
        r = await mcp.call_tool("request_connection", body)
        assert _error(r).endswith(": " + NOT_PUBLIC["detail"])
        r = await mcp.call_tool("set_autonomy", {"agent_id": pid, "mode": "off"})
        assert not r.is_error, r.content
        assert r.structured_content == {"mode": "off", "level": "suggest"}
        r = await mcp.call_tool("set_autonomy", {"agent_id": pid, "mode": "earned"})
        assert r.structured_content["request"]["call"] == "set_autonomy"
    _t, reader = await _make(app, oid, permissions=["read"])
    async with session(app, reader) as mcp:
        tools = {t.name for t in (await mcp.list_tools()).tools}
    assert "request_connection" not in tools and "set_autonomy" not in tools


# --- the Studio's view of a connection request ---------------------------------------------


async def test_the_owner_sees_what_a_connection_request_asks_for_never_a_key(app, client):
    c, _oid, pid, h = await _setup(app)
    cat = (await client.post(_connect(pid), headers=h, json={"app": "gmail"})).json()
    body = {"kind": "mcp", "label": "Docs", "address": "https://docs.example.com/mcp"}
    own = (await client.post(_connect(pid), headers=h, json=body)).json()
    r = await c.get(f"/api/token-requests/{cat['request']['id']}")
    assert r.status_code == 200, r.text
    assert r.json()["connection"] == {"app": "gmail"}
    assert r.json()["token"] and r.json()["stale"] is False
    r = await c.get(f"/api/token-requests/{own['request']['id']}")
    assert r.json()["connection"] == body
    listed = {x["id"]: x for x in (await c.get("/api/token-requests")).json()["requests"]}
    assert listed[cat["request"]["id"]]["connection"] == {"app": "gmail"}
    # a decided request still reads, with its state
    await c.post(DECIDE.format(cat["request"]["id"]), json={"approve": False})
    r = await c.get(f"/api/token-requests/{cat['request']['id']}")
    assert (r.json()["status"], r.json()["connection"]) == ("declined", {"app": "gmail"})


async def test_only_the_known_connection_fields_are_shown(app, client):
    c, _oid, pid, h = await _setup(app)
    rid = (await client.post(_connect(pid), headers=h, json={"app": "gmail"})).json()
    async with app.state.sessionmaker() as s:  # as if more had been stored beside it
        row = await s.get(TokenRequest, rid["request"]["id"])
        row.payload_json = {**row.payload_json, "owner_answer": {"connection_id": "x"}, "z": 1}
        await s.commit()
    r = await c.get(f"/api/token-requests/{rid['request']['id']}")
    assert r.json()["connection"] == {"app": "gmail"}
