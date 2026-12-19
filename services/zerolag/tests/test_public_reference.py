"""`GET /api/docs/reference`: the public reference of `/v1` and `/mcp`, built from the code's
own tables (the `/v1` calls, the confirmation requests, the MCP tools, the permissions and the
skills index), the same bytes for everyone."""

import ast
import inspect
import re
import textwrap
from pathlib import Path

import httpx
from pydantic import BaseModel
from test_personal_tokens import _make as _make_token

from zerolag.outside import permissions
from zerolag.outside.account_mcp import TOOL_PERMISSIONS
from zerolag.public_api import reference
from zerolag.public_api import requests as token_requests
from zerolag.public_api.core import CALLS
from zerolag.public_api.core import router as v1_router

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
        assert c["request"] == declared.body
        assert set(c) == {
            "name", "method", "path", "permission", "summary", "request", "confirm",
            "confirm_note",
        }  # fmt: skip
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
    noted = {n for n, c in calls.items() if c["confirm_note"] is not None}
    assert noted == {
        "approve_plan", "keep_improvement", "revert_version", "set_autonomy", "set_can_ask",
        token_requests.CONNECTION_CALL,
    }  # fmt: skip
    for name in noted:
        note = calls[name]["confirm_note"]
        assert note[0].isupper() and note.endswith(".") and "\n" not in note


def test_every_kind_of_request_is_in_the_confirm_table():
    """A call that can become a request is named in `CONFIRM`, and only those are."""
    assert set(reference.CONFIRM) == set(token_requests.EXECUTORS)
    names = {c.name for c in CALLS.values()}
    assert set(reference.CONFIRM) <= names
    assert {mode for mode, _note in reference.CONFIRM.values()} <= {
        "always",
        "when_confirmations_on",
    }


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
    assert rows, "no permission rows parsed from personal-tokens.ts: did OFFERED_PERMISSIONS move?"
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


# --- each call's declared body is what its handler reads --------------------------------


def _handlers() -> dict[tuple[str, str], object]:
    out = {}
    for route in v1_router.routes:
        for method in route.methods:
            out[(method, route.path)] = route.endpoint.__wrapped__
    return out


def _resolve(fn, node):
    """The object a call's target names in `fn`'s module, or None."""
    scope = fn.__globals__
    if isinstance(node, ast.Name):
        return scope.get(node.id)
    if isinstance(node, ast.Attribute):
        base = _resolve(fn, node.value)
        return getattr(base, node.attr, None) if base is not None else None
    return None


def _ours(obj) -> bool:
    return inspect.isfunction(obj) and obj.__module__.startswith("zerolag.public_api")


def _read_keys(fn, seen: set) -> set[str]:
    """The body fields `fn` reads, and every `/v1` helper it calls: `body.get("x")`,
    `body["x"]`, `form.get("x")`, string `frozenset`s (literal or a module constant), and the
    fields of a model built from `**body`."""
    if fn in seen:
        return set()
    seen.add(fn)
    tree = ast.parse(textwrap.dedent(inspect.getsource(fn)))
    keys: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            target = node.func
            if (
                isinstance(target, ast.Attribute)
                and target.attr == "get"
                and isinstance(target.value, ast.Name)
                and target.value.id in ("body", "form")
                and node.args
                and isinstance(node.args[0], ast.Constant)
            ):
                keys.add(node.args[0].value)
            if isinstance(target, ast.Name) and target.id == "frozenset" and node.args:
                arg = node.args[0]
                if isinstance(arg, ast.Set):
                    keys |= {e.value for e in arg.elts if isinstance(e, ast.Constant)}
            found = _resolve(fn, target)
            if (
                inspect.isclass(found)
                and issubclass(found, BaseModel)
                and any(isinstance(k.value, ast.Name) and k.value.id == "body" and k.arg is None
                        for k in node.keywords)
            ):  # fmt: skip
                keys |= set(found.model_fields)
            if (
                isinstance(target, ast.Attribute)
                and target.attr == "model_validate"
                and inspect.isclass(found := _resolve(fn, target.value))
                and issubclass(found, BaseModel)
                and node.args
                and isinstance(node.args[0], ast.Name)
                and node.args[0].id == "body"
            ):  # `Model.model_validate(body)`
                keys |= set(found.model_fields)
                continue
            if _ours(found):
                keys |= _read_keys(found, seen)
        elif (
            isinstance(node, ast.Subscript)
            and isinstance(node.value, ast.Name)
            and node.value.id == "body"
            and isinstance(node.slice, ast.Constant)
        ):
            keys.add(node.slice.value)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            value = fn.__globals__.get(node.id)
            if isinstance(value, frozenset) and value and all(isinstance(v, str) for v in value):
                keys |= value
    return keys


def test_each_calls_declared_body_is_what_its_handler_reads():
    for key, handler in _handlers().items():
        declared = CALLS[key]
        read = _read_keys(handler, set())
        given = set(declared.body or {})
        assert read == given, (
            f"{declared.name}: its handler reads {sorted(read)}, the call declares {sorted(given)}"
        )
        for field, description in (declared.body or {}).items():
            assert description and description.strip() == description, (declared.name, field)


def _reads_a_body(fn, seen: set) -> bool:
    """Whether `fn`, or a `/v1` helper it calls, reads the request body: `json_body(…)`,
    `request.json()`, `request.body()` or `….form()`."""
    if fn in seen:
        return False
    seen.add(fn)
    for node in ast.walk(ast.parse(textwrap.dedent(inspect.getsource(fn)))):
        if not isinstance(node, ast.Call):
            continue
        target = node.func
        name = target.id if isinstance(target, ast.Name) else getattr(target, "attr", None)
        if name == "json_body" or name == "form":
            return True
        if name in ("json", "body") and isinstance(target, ast.Attribute):
            owner = target.value
            owner_name = owner.id if isinstance(owner, ast.Name) else getattr(owner, "attr", "")
            if owner_name == "request":
                return True
        found = _resolve(fn, target)
        if _ours(found) and _reads_a_body(found, seen):
            return True
    return False


def test_a_call_that_reads_a_body_declares_one():
    for key, handler in _handlers().items():
        declared = CALLS[key]
        if _reads_a_body(handler, set()):
            assert declared.body is not None, f"{declared.name} reads a body it doesn't declare"
