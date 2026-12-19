"""`GET /api/docs/reference`: the public reference of `/v1` and `/mcp`, built from the code's
own tables (the `/v1` calls, the confirmation requests, the MCP tools, the permissions and the
skills index), the same bytes for everyone."""

import re
from pathlib import Path

import httpx
from test_personal_tokens import _make as _make_token

from zerolag.outside import permissions
from zerolag.outside.account_mcp import TOOL_PERMISSIONS
from zerolag.public_api import reference
from zerolag.public_api import requests as token_requests
from zerolag.public_api.core import CALLS

PATH = "/api/docs/reference"
PW = "correct-horse-battery"
STUDIO_COPY = Path(__file__).parents[3] / "apps" / "studio" / "lib" / "personal-tokens.ts"


def _shown(permission):
    return permission if isinstance(permission, str) else list(permission)


async def test_is_public_json_and_cacheable(client, settings):
    r = await client.get(PATH)
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/json")
    assert r.headers["cache-control"] == "public, max-age=300"
    body = r.json()
    base = settings.public_base_url.rstrip("/")
    assert body["api_base"] == base
    assert body["mcp_url"] == base + "/mcp"
    assert body["studio"] == settings.studio_base_url.rstrip("/")


async def test_every_v1_call_appears_once_with_its_permission(client):
    calls = (await client.get(PATH)).json()["calls"]
    keys = [(c["method"], c["path"]) for c in calls]
    assert len(keys) == len(set(keys))
    assert set(keys) == set(CALLS)
    for c in calls:
        declared = CALLS[(c["method"], c["path"])]
        assert c["name"] == declared.name
        assert c["permission"] == _shown(declared.permission)
        assert c["summary"], f"{c['name']} has no summary"
        assert c["summary"] == c["summary"].strip() and "\n" not in c["summary"]
        assert c["confirm"] in ("always", "when_confirmations_on", "never")
        assert c["request"] is None or isinstance(c["request"], dict)
    by_name = {c["name"]: c for c in calls}
    assert by_name["get_task"]["permission"] == ["use", "delegate"]  # any one of them
    assert by_name["whoami"]["permission"] == "any"


async def test_confirm_follows_the_requests_table(client):
    calls = {c["name"]: c for c in (await client.get(PATH)).json()["calls"]}
    assert calls["deploy_agent"]["confirm"] == "when_confirmations_on"
    assert calls["undeploy_agent"]["confirm"] == "when_confirmations_on"
    assert calls["approve_plan"]["confirm"] == "when_confirmations_on"
    assert calls[token_requests.USE_TOKEN_CALL]["confirm"] == "always"
    assert calls[token_requests.CONNECTION_CALL]["confirm"] == "always"
    assert calls["pause_employee"]["confirm"] == "never"
    assert calls["list_agents"]["confirm"] == "never"


def test_every_kind_of_request_is_in_the_confirm_table():
    """A call that can become a request is named in `CONFIRM`, and only those are."""
    assert set(reference.CONFIRM) == set(token_requests.EXECUTORS)
    names = {c.name for c in CALLS.values()}
    assert set(reference.CONFIRM) <= names
    assert set(reference.CONFIRM.values()) <= {"always", "when_confirmations_on"}


async def test_every_mcp_tool_appears(client):
    tools = (await client.get(PATH)).json()["mcp_tools"]
    assert [t["name"] for t in tools] == list(TOOL_PERMISSIONS)
    for t in tools:
        assert t["permission"] == _shown(TOOL_PERMISSIONS[t["name"]])


async def test_permissions_in_order_with_what_they_include(client):
    perms = (await client.get(PATH)).json()["permissions"]
    assert [p["name"] for p in perms] == list(permissions.PERMISSIONS)
    for p in perms:
        assert p["description"]
        assert p["implies"] == (["read"] if p["name"] in permissions.IMPLY_READ else [])
    approve = next(p for p in perms if p["name"] == "approve")
    assert approve["requires"] == ["use"]


def test_permission_copy_matches_the_studio_token_page():
    """The Studio's token page and the reference say the same about each permission."""
    text = STUDIO_COPY.read_text(encoding="utf-8")
    rows = re.findall(
        r'value:\s*"([^"]+)",\s*label:\s*"[^"]*",\s*description:\s*"((?:[^"\\]|\\.)*)"', text
    )
    assert dict(rows) == reference.DESCRIPTIONS
    assert list(reference.DESCRIPTIONS) == list(permissions.PERMISSIONS)


async def test_skills_are_the_skills_index(client):
    body = (await client.get(PATH)).json()
    assert body["skills"] == (await client.get("/skills")).json()


async def test_same_bytes_signed_in_and_nothing_of_the_account(app, client):
    anonymous = await client.get(PATH)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as signed_in:
        email = "reference-owner@example.com"
        r = await signed_in.post("/api/auth/signup", json={"email": email, "password": PW})
        assert r.status_code == 201
        agent_name = "Quokka ledger reconciler 7731"
        r = await signed_in.post("/api/projects", json={"prompt": agent_name})
        assert r.status_code in (200, 201)
        owner_id = (await signed_in.get("/api/auth/me")).json()["id"]
        _, plaintext = await _make_token(app, owner_id)
        assert signed_in.cookies  # a session cookie goes with the call
        with_session = await signed_in.get(PATH)
        with_bearer = await signed_in.get(PATH, headers={"Authorization": f"Bearer {plaintext}"})
    assert with_session.status_code == 200
    assert with_session.content == anonymous.content == with_bearer.content
    text = anonymous.text
    secret = app.state.settings.zerolag_secret_key
    for leak in (email, agent_name, plaintext, "zlp_", owner_id):
        assert leak not in text
    if secret is not None and secret.get_secret_value():
        assert secret.get_secret_value() not in text
