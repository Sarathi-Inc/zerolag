"""`GET /api/docs/reference`: the public reference of `/v1` and `/mcp`, built from the code's own
tables so it can't drift: the `/v1` calls (`core.CALLS`, each handler's docstring and the app's
OpenAPI), which calls become confirmation requests (`CONFIRM`, checked against the registered
kinds of request), the MCP tools (`account_mcp.TOOL_PERMISSIONS`), the permissions and the
skills index. Public (no session, no token) and the same bytes for everyone: it holds nothing
of any account, only this server's addresses."""

import json
from typing import Any

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import Response

from zerolag.outside import permissions
from zerolag.outside.account_mcp import TOOL_PERMISSIONS
from zerolag.public_api import requests
from zerolag.public_api.core import CALLS
from zerolag.public_api.core import router as v1_router
from zerolag.tool_skills.routes import index as skills_index

PATH = "/api/docs/reference"
ALWAYS = "always"  # always a request the owner answers, whatever the token's confirmations
WHEN_ON = "when_confirmations_on"  # a request only when the token's confirm_risky is on
NEVER = "never"

# Every call that can become a confirmation request (`requests.register`), and when it does.
CONFIRM: dict[str, str] = {
    requests.CONNECTION_CALL: ALWAYS,
    requests.USE_TOKEN_CALL: ALWAYS,
    "approve_plan": WHEN_ON,
    "deploy_agent": WHEN_ON,
    "undeploy_agent": WHEN_ON,
    "set_autonomy": WHEN_ON,  # choosing earned autonomy
    "keep_improvement": WHEN_ON,
    "revert_version": WHEN_ON,
    "set_can_ask": WHEN_ON,  # an active AI employee's Can ask list
}

# The Studio token page's words for each permission (`apps/studio/lib/personal-tokens.ts`,
# `OFFERED_PERMISSIONS`); a test keeps the two the same.
DESCRIPTIONS: dict[str, str] = {
    "read": "Read — see agents, plans, versions, tests, activity, approvals and usage.",
    "read:sensitive": (
        "Read details — also allowed actions and custom app addresses. Never secret values."
    ),
    "build": (
        "Build — start agents, talk to their builder, approve plans, run tests and "
        "improvements. Risky and live changes wait for you."
    ),
    "use": (
        "Use — give AI employees tasks and call your deployed agents. Agent calls count "
        "against your daily cap, not the token's."
    ),
    "approve": (
        "Approve in your app — answer this AI employee's approvals from the app that started "
        "the task. Paying, deleting and new kinds of actions still come here."
    ),
    "delegate": (
        "Delegate — ask Delegate. It can act across your account; actions still wait for your "
        "approval."
    ),
    "deploy": "Deploy — deploy, take offline, pause and resume. Deploying waits for you.",
    "admin": "Admin — ask to connect apps and change autonomy. Connections always wait for you.",
}
REQUIRES: dict[str, list[str]] = {"approve": ["use"]}  # `permissions.normalise` refuses alone
HEADERS = {
    "cache-control": "public, max-age=300",
    "x-content-type-options": "nosniff",
    "referrer-policy": "no-referrer",
}
STATE_KEY = "docs_reference"  # app.state: the reference's bytes, made once

router = APIRouter(include_in_schema=False)


def _shown(permission: str | tuple[str, ...]) -> str | list[str]:
    return permission if isinstance(permission, str) else list(permission)


def _resolve(schema: Any, components: dict[str, Any], seen: frozenset[str] = frozenset()) -> Any:
    """`schema` with each `#/components/schemas/…` reference written out in place."""
    if isinstance(schema, list):
        return [_resolve(s, components, seen) for s in schema]
    if not isinstance(schema, dict):
        return schema
    ref = schema.get("$ref")
    if isinstance(ref, str) and ref.startswith("#/components/schemas/"):
        name = ref.rsplit("/", 1)[-1]
        if name in seen:
            return {"title": name}  # a model that holds itself: named, not repeated
        return _resolve(components.get(name, {}), components, seen | {name})
    return {k: _resolve(v, components, seen) for k, v in schema.items()}


def _request_schema(openapi: dict[str, Any], method: str, path: str) -> dict[str, Any] | None:
    operation = openapi.get("paths", {}).get(path, {}).get(method.lower(), {})
    content = operation.get("requestBody", {}).get("content", {})
    schema = content.get("application/json", {}).get("schema")
    if schema is None:
        return None
    return _resolve(schema, openapi.get("components", {}).get("schemas", {}))


def _summaries() -> dict[tuple[str, str], str]:
    """Each `/v1` call's summary: the first line of its handler's docstring."""
    out: dict[tuple[str, str], str] = {}
    for route in v1_router.routes:
        path, methods = getattr(route, "path", None), getattr(route, "methods", None)
        endpoint = getattr(route, "endpoint", None)
        if path is None or not methods or endpoint is None:
            continue
        lines = (endpoint.__doc__ or "").strip().splitlines()
        for method in methods:
            out[(method, path)] = lines[0].strip() if lines else ""
    return out


def _calls(app: FastAPI) -> list[dict[str, Any]]:
    openapi = app.openapi()
    summaries = _summaries()
    rows = []
    for (method, path), declared in sorted(CALLS.items(), key=lambda kv: (kv[0][1], kv[0][0])):
        rows.append(
            {
                "name": declared.name,
                "method": method,
                "path": path,
                "permission": _shown(declared.permission),
                "summary": summaries.get((method, path), ""),
                "request": _request_schema(openapi, method, path),
                "confirm": CONFIRM.get(declared.name, NEVER),
            }
        )
    return rows


def build(request: Request) -> dict[str, Any]:
    """The reference for this server."""
    settings = request.app.state.settings
    api_base = settings.public_base_url.rstrip("/")
    return {
        "api_base": api_base,
        "mcp_url": f"{api_base}/mcp",
        "studio": settings.studio_base_url.rstrip("/"),
        "permissions": [
            {
                "name": p,
                "description": DESCRIPTIONS[p],
                "implies": ["read"] if p in permissions.IMPLY_READ else [],
                "requires": REQUIRES.get(p, []),
            }
            for p in permissions.PERMISSIONS
        ],
        "calls": _calls(request.app),
        "mcp_tools": [
            {"name": name, "permission": _shown(permission)}
            for name, permission in TOOL_PERMISSIONS.items()
        ],
        "skills": skills_index(request),
    }


@router.get(PATH)
async def get_reference(request: Request) -> Response:
    """The same bytes for every caller, made once per process: nothing in it depends on who
    asks."""
    body = getattr(request.app.state, STATE_KEY, None)
    if body is None:
        body = json.dumps(build(request), ensure_ascii=False).encode("utf-8")
        setattr(request.app.state, STATE_KEY, body)
    return Response(body, media_type="application/json", headers=HEADERS)
