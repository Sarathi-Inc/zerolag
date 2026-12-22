"""Level 10 plan 4, Task 6: personal tokens (`/v1` and `/mcp`) and shared memory and connections.

Memory has no `/v1` call or `/mcp` tool, so a shared fact never leaves through a token. A token's
connection list is its owner's own connections only: a colleague's shared connection, its
secrets, provider id and config never show, and a card routed to its approver isn't the
approver's to list there.
"""

# ruff: noqa: F401, F811  (fixtures)

from test_account_mcp import running, session
from test_outside_routes import _auth
from test_outside_tasks import running_app, settings
from test_personal_tokens import _make
from test_shared_connections import SEND, _agent, _connect, _run, _share, _token

from zerolag.accounts.models import User
from zerolag.connections import crypto
from zerolag.connections.fake import FakeProvider
from zerolag.connections.provider import ActionInfo, AppInfo
from zerolag.orgs import service as orgs
from zerolag.public_api import core

PERMISSIONS = ["read:sensitive", "use", "delegate", "approve"]
SECRETS = {
    "shared connection": "Team Gmail 7f3",
    "provider id": "ref-secret-7f3",
    "config": "cfg-secret-7f3",
    "address": "crm.internal.example",
    "secret": "sk-secret-7f3",
}
ARGS = {"recipient_email": "b-args-7f3@x.test", "body": "B-body-7f3"}


async def _signup(client, email: str) -> str:
    r = await client.post("/api/auth/signup", json={"email": email, "password": "pw-7f3-long-x"})
    assert r.status_code == 201, r.text
    client.cookies.clear()
    return r.json()["id"]


async def _team(app, client) -> dict[str, str]:
    """A, with B (who A's things are shared with) and C (who approves) in A's organisation."""
    ids = {k: await _signup(client, f"{k}@x.io") for k in ("a", "b", "c")}
    async with app.state.sessionmaker() as db:
        admin = await db.get(User, ids["a"])
        for k in ("b", "c"):
            user = await db.get(User, ids[k])
            invite = await orgs.invite(db, admin, user.email, "member")
            await orgs.accept(db, user, invite.id)
        await db.commit()
    return ids


def _provider(app) -> FakeProvider:
    fake = FakeProvider()
    fake.apps = [AppInfo("gmail", "Gmail"), AppInfo("slack", "Slack")]
    fake.actions["gmail"] = [ActionInfo(SEND, "Send an email")]
    app.state.connection_providers = {"composio": fake}
    return fake


async def _shared_connections(app, ids: dict[str, str]) -> str:
    """A's Gmail and custom CRM shared with the organisation at `act`, approved by C; B's own
    Slack; a card of B's AI employee on A's Gmail. Returns B's Slack connection id."""
    gmail = await _connect(
        app,
        ids["a"],
        "gmail",
        SECRETS["shared connection"],
        provider_ref=SECRETS["provider id"],
        config={"auth_header": SECRETS["config"]},
        secret_ciphertext=crypto.encrypt(SECRETS["secret"], app.state.settings),
    )
    crm = await _connect(
        app,
        ids["a"],
        "crm",
        "A's CRM",
        provider="http",
        config={"base_url": f"https://{SECRETS['address']}/api"},
        secret_ciphertext=crypto.encrypt(SECRETS["secret"], app.state.settings),
    )
    for conn in (gmail, crm):
        await _share(app, ids["a"], conn.id, "act", approver_id=ids["c"])
    own = await _connect(app, ids["b"], "slack", "B's Slack")
    agent = await _agent(app, ids["b"], {"gmail": None})
    out = await _run(app, await _token(app, ids["b"], "employee", agent_id=agent), SEND, ARGS)
    assert out["status"] == "approval_required", out
    return own.id


def test_memory_has_no_v1_call_or_mcp_tool():
    from zerolag.outside import account_mcp

    assert not [p for _m, p in core.CALLS if "memor" in p]
    assert not [t for t in account_mcp.TOOL_PERMISSIONS if "memor" in t]


async def test_v1_and_mcp_keep_memory_unexposed(running, client):
    app = running
    ids = await _team(app, client)
    _row, plain = await _make(app, ids["b"], permissions=PERMISSIONS)
    for path in ("/v1/memory", "/v1/memory/shared", "/v1/memories"):
        r = await client.get(path, headers=_auth(plain))
        assert r.status_code == 404, (path, r.text)
    async with session(app, plain) as mcp:
        names = [t.name for t in (await mcp.list_tools()).tools]
    assert names and not [n for n in names if "memor" in n]


async def test_v1_and_mcp_connection_lists_stay_own_only(running, client):
    app = running
    _provider(app)
    ids = await _team(app, client)
    own = await _shared_connections(app, ids)
    tokens = {k: (await _make(app, ids[k], permissions=PERMISSIONS))[1] for k in ("b", "c")}
    # B's list is B's own Slack only; C's is empty. The tool answers as the route does.
    for who, want in (("b", [own]), ("c", [])):
        r = await client.get("/v1/connections", headers=_auth(tokens[who]))
        assert r.status_code == 200, r.text
        assert [c["id"] for c in r.json()["connections"]] == want, who
        async with session(app, tokens[who]) as mcp:
            got = await mcp.call_tool("list_connections", {})
            assert not got.is_error, got.content
            assert got.structured_content == r.json(), who
            cards = await mcp.call_tool("list_approvals", {})
            assert not cards.is_error, cards.content
        # B's card is B's to list (its requester); the approver answers it in Zerolag only.
        listed = (await client.get("/v1/approvals", headers=_auth(tokens[who]))).json()
        assert cards.structured_content == listed
        assert len(listed["approvals"]) == (1 if who == "b" else 0), who
    # No read call shows A's shared connections, their secrets or B's arguments.
    for who, plain in tokens.items():
        for method, path in core.CALLS:
            if method != "GET" or "{" in path:
                continue
            text = (await client.get(path, headers=_auth(plain))).text
            avoid = SECRETS | ({"B's arguments": ARGS["body"]} if who == "c" else {})
            leaked = [k for k, v in avoid.items() if v in text]
            assert not leaked, (who, path, leaked)
