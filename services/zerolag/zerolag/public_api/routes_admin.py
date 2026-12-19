"""`/v1` calls for a token with `admin`: ask to connect an app for an agent, and change an agent's
autonomy.

Connecting is always a request (whatever the token's `confirm_risky`): the signed-in owner
connects the app on the Connections page (the answer's `link`) and completes the request with
that connection, so no key ever passes through a token. A connection serves all the owner's
agents, so an app already connected is only reported, and a second ask for an app this token
already asked for (still pending) gets that request back. A body naming a key is refused. A
custom app's address is checked as public first (the Connections page's own check). The owner's
connection completes it only when it is theirs, active and for the app asked for; anything else
ends the request `failed` with a sentence.

Which apps an agent may use still changes only through its plan (plan 2's risk check).

Autonomy runs the Studio's own setting: Suggest and Off are direct; Earned (the agent releases
improvements by itself) is a request when the token's confirmations are on. The autonomy
setting records no actor, so a direct change is only in the token's audit log.
"""

import re
from typing import Any

import httpx
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.accounts.models import User
from zerolag.autonomy import routes as autonomy_routes
from zerolag.autonomy.models import AgentAutonomy
from zerolag.autonomy.store import ensure_row
from zerolag.builder.models import Project
from zerolag.connections import routes as connection_routes
from zerolag.connections.composio import ComposioError
from zerolag.connections.custom import CustomError, check_address, custom_app_slug
from zerolag.connections.models import Connection
from zerolag.connections.service import providers
from zerolag.handoffs import members
from zerolag.outside.keys import OutsideRefused
from zerolag.outside.models import TokenRequest
from zerolag.public_api import requests
from zerolag.public_api.body import json_body
from zerolag.public_api.core import Ctx, Requested, agent, call, request_for
from zerolag.scoped import OwnerScope
from zerolag.sharing.access import AgentAccess

CONNECT = requests.CONNECTION_CALL
AUTONOMY = "set_autonomy"
KINDS = ("http", "mcp")
LABEL_MAX = 80
ADDRESS_MAX = 2000
CATALOGUE_FIELDS = frozenset({"app"})
CUSTOM_FIELDS = frozenset({"kind", "label", "address"})
# a field or query parameter whose name looks like it carries a key
KEY_LIKE = re.compile(r"secret|key|auth|token|password|header|credential", re.IGNORECASE)
KEYS_HERE = "Keys are entered in Zerolag, never sent here."
BAD_CONNECT = (
    'Send {"app": …} for an app in the catalogue, or {"kind": "http" or "mcp", "label": …, '
    '"address": …} for your own (a label of up to 80 characters).'
)
BAD_MODE = 'Send {"mode": "earned", "suggest" or "off"}.'
NOT_IN_CATALOGUE = "That app isn't in the catalogue."
CHOOSE_CONNECTION = "Choose the connection you made for this request."
NOT_READY = "That connection isn't ready yet. Finish connecting it, then try again."
OTHER_APP = "That connection is for another app. Choose the one this asks for."
CATALOGUE_FAILED = "Zerolag couldn't reach the app catalogue. Try again in a minute."


# --- connection requests -----------------------------------------------------------------


def _link(ctx: Ctx, request_id: str) -> str:
    base = ctx.request.app.state.settings.studio_base_url.rstrip("/")
    return f"{base}/connections?request={request_id}"


async def _catalogue_name(ctx: Ctx, slug: str) -> str:
    """The catalogue app's name, as the Connections page finds it."""
    provider = providers(ctx.request.app).get("composio")
    if provider is None:
        raise OutsideRefused(409, connection_routes.NOT_SET_UP)
    try:
        hits = await provider.list_apps(ctx.owner.id, slug, 20)
    except ComposioError:
        raise OutsideRefused(502, CATALOGUE_FAILED) from None
    found = next((a for a in hits if a.slug == slug), None)
    if found is None:
        raise OutsideRefused(422, NOT_IN_CATALOGUE)
    return found.name


def _no_key_in(address: str) -> None:
    """Refuses an address carrying a key: a user or password in it, or a query parameter
    named like a key. Never echoes it."""
    try:
        url = httpx.URL(address)
    except httpx.InvalidURL:
        return  # `check_address` says it isn't a valid address
    if url.userinfo or any(KEY_LIKE.search(name) for name in url.params):
        raise OutsideRefused(422, KEYS_HERE)


def _fields(body: dict[str, Any]) -> None:
    """Only the known fields, of one shape: any field named like a key is refused with the
    keys sentence; any other unknown field, or `app` mixed with a custom app's fields, with
    the shape sentence."""
    unknown = [name for name in body if name not in CATALOGUE_FIELDS | CUSTOM_FIELDS]
    if any(KEY_LIKE.search(str(name)) for name in unknown):
        raise OutsideRefused(422, KEYS_HERE)
    if unknown or ("app" in body and CUSTOM_FIELDS & body.keys()):
        raise OutsideRefused(422, BAD_CONNECT)


def _custom(body: dict[str, Any]) -> dict[str, str]:
    """A custom app's kind, label and address, the address checked as public."""
    kind, label, address = body.get("kind"), body.get("label"), body.get("address")
    if kind not in KINDS or not isinstance(label, str) or not isinstance(address, str):
        raise OutsideRefused(422, BAD_CONNECT)
    label, address = label.strip(), address.strip()
    if not label or len(label) > LABEL_MAX or not address or len(address) > ADDRESS_MAX:
        raise OutsideRefused(422, BAD_CONNECT)
    _no_key_in(address)
    try:
        check_address(address)
    except CustomError as exc:
        raise OutsideRefused(422, str(exc)) from None
    return {"kind": kind, "label": label, "address": address}


REQUEST_CONNECTION_BODY = {
    "app": "text, up to 100 characters: a catalogue app's id; or send kind, label and address",
    "kind": "http or mcp: your own app's kind (with label and address, never with app)",
    "label": "text, 1 to 80 characters: your own app's name",
    "address": "text, up to 2,000 characters: your own app's public address, with no key in it",
}


@call(
    "POST",
    "/v1/agents/{project_id}/connections/requests",
    CONNECT,
    "admin",
    body=REQUEST_CONNECTION_BODY,
)
async def request_connection(ctx: Ctx, project_id: str) -> dict[str, Any]:
    """Ask the owner to connect an app for the agent; it always waits for them. A connection
    serves all the owner's agents: when the app is already connected, the answer (200) is
    `{"connected": …, "message": …}` and nothing is asked; when this token already asked for
    it and that request still waits, the answer is that request (202, `"already_asked": true`)."""
    body = await json_body(ctx.request, BAD_CONNECT)
    return await request_connection_view(ctx, project_id, body)


async def request_connection_view(
    ctx: Ctx, project_id: str, body: dict[str, Any]
) -> dict[str, Any]:
    """A request: `{"request": …, "link": …}` (202), the link opening the Connections page on
    it; this token's pending request for the same app when there is one (`already_asked`); or
    `{"connected": …, "message": …}` when the owner already has the app connected. Never makes
    a connection itself."""
    _fields(body)
    access = await agent(ctx, project_id)
    if "app" in body:
        slug = body["app"]
        if not isinstance(slug, str) or not 0 < len(slug.strip()) <= 100:
            raise OutsideRefused(422, BAD_CONNECT)
        slug = slug.strip().lower()
        what = f"Connect {await _catalogue_name(ctx, slug)}"
        payload: dict[str, Any] = {"app": slug}
    else:
        payload = _custom(body)
        what = f"Add {payload['label']}"
    project, db = access.project, ctx.db
    connected = await _connected(db, ctx.owner.id, payload)
    if connected is not None:
        shown = connected.label or connected.app
        return {
            "connected": {"id": connected.id, "app": connected.app, "name": shown},
            "message": f"{shown} is already connected. All your agents can use it.",
        }
    waiting = await _waiting(db, ctx.token.id, payload)
    if waiting is not None:
        raise Requested(waiting, {"link": _link(ctx, waiting.id), "already_asked": True})
    name = await members.name_of(db, ctx.owner.id, project.id)
    asked = await requests.create(
        db, ctx.token, CONNECT, project, f"{what} for {name}", {}, payload
    )
    raise Requested(asked, {"link": _link(ctx, asked.id)})


async def _connected(db: AsyncSession, owner_id: str, payload: dict[str, Any]) -> Connection | None:
    """The owner's active connection for the app asked for, if any."""
    rows = await db.scalars(
        select(Connection)
        .where(Connection.owner_id == owner_id, Connection.status == "active")
        .order_by(Connection.created_at)
    )
    return next((c for c in rows if _matches(c, payload)), None)


def _same_app(a: dict[str, Any], b: dict[str, Any]) -> bool:
    if "app" in a or "app" in b:
        return a.get("app") == b.get("app")
    same_label = custom_app_slug(str(a.get("label"))) == custom_app_slug(str(b.get("label")))
    return a.get("kind") == b.get("kind") and same_label


async def _waiting(db: AsyncSession, token_id: str, payload: dict[str, Any]) -> TokenRequest | None:
    """This token's pending request for the same app (any agent), if any."""
    await requests.expire(db, token_id=token_id)
    rows = await db.scalars(
        select(TokenRequest)
        .where(
            TokenRequest.token_id == token_id,
            TokenRequest.call == CONNECT,
            TokenRequest.status == "pending",
        )
        .order_by(TokenRequest.created_at)
    )
    return next((r for r in rows if _same_app(dict(r.payload_json or {}), payload)), None)


def _matches(conn: Connection, payload: dict[str, Any]) -> bool:
    if "app" in payload:
        return conn.provider == "composio" and conn.app == payload["app"]
    same_label = custom_app_slug(conn.label or "") == custom_app_slug(str(payload.get("label")))
    return conn.provider == payload.get("kind") and same_label


async def _complete_connection(
    app: FastAPI, owner: User, project: Project, pin: dict, payload: dict
) -> dict[str, Any]:
    """The owner's chosen connection completes the request: theirs, active and for the app
    asked for. It changes nothing; the answer names the connection."""
    chosen = (payload.get(requests.OWNER_ANSWER) or {}).get("connection_id")
    if not isinstance(chosen, str) or not chosen:
        raise OutsideRefused(409, CHOOSE_CONNECTION)
    async with app.state.sessionmaker() as db:
        conn = await db.scalar(
            select(Connection).where(Connection.id == chosen, Connection.owner_id == owner.id)
        )
    if conn is None:
        raise OutsideRefused(404, connection_routes.NOT_FOUND)
    if not _matches(conn, payload):
        raise OutsideRefused(409, OTHER_APP)
    if conn.status != "active":
        raise OutsideRefused(409, NOT_READY)
    return {"connection": {"id": conn.id, "app": conn.app, "name": conn.label or conn.app}}


async def _connection_stale(db: AsyncSession, project: Project, pin: dict, payload: dict) -> bool:
    return False  # nothing about the agent can move on: the owner connects the app


# --- autonomy ----------------------------------------------------------------------------


def _answer(view: dict[str, Any]) -> dict[str, Any]:
    level = "automatic" if (view["mode"], view["standing"]) == ("earned", "automatic") else None
    return {"mode": view["mode"], "level": level or "suggest"}


async def _set(request: Any, access: AgentAccess, mode: str) -> dict[str, Any]:
    body = autonomy_routes.AutonomyBody(mode=mode)
    return _answer(await autonomy_routes.set_autonomy(request, access, body))


SET_AUTONOMY_BODY = {
    "mode": "earned, suggest or off",
}


@call("PUT", "/v1/agents/{project_id}/autonomy", AUTONOMY, "admin", body=SET_AUTONOMY_BODY)
async def set_autonomy(ctx: Ctx, project_id: str) -> dict[str, Any]:
    """Change how much the agent may change by itself; earned autonomy waits for you."""
    body = await json_body(ctx.request, BAD_MODE)
    return await set_autonomy_view(ctx, project_id, body.get("mode"))


async def set_autonomy_view(ctx: Ctx, project_id: str, mode: Any) -> dict[str, Any]:
    """`{"mode", "level"}`; raising it to Earned with the token's confirmations on is a
    request (pinned to the mode it replaces)."""
    if not isinstance(mode, str) or mode not in ("earned", "suggest", "off"):
        raise OutsideRefused(422, BAD_MODE)
    access = await agent(ctx, project_id)
    project, db = access.project, ctx.db
    _project, plan = await autonomy_routes._project(access)
    autonomy_routes.check_settable(plan)
    if mode == "earned" and ctx.token.confirm_risky:
        current = (await ensure_row(db, project.id, project.owner_id)).mode
        if current != "earned":
            name = await members.name_of(db, ctx.owner.id, project.id)
            summary = f"Let {name} release improvements by itself"
            pin, payload = {"mode": current}, {"mode": mode}
            asked = await requests.create(db, ctx.token, AUTONOMY, project, summary, pin, payload)
            raise Requested(asked)
    return await _set(ctx.request, access, mode)


async def _autonomy_stale(db: AsyncSession, project: Project, pin: dict, payload: dict) -> bool:
    current = await db.scalar(
        select(AgentAutonomy.mode).where(AgentAutonomy.project_id == project.id)
    )
    return current != pin.get("mode")


async def _autonomy_as_owner(
    app: FastAPI, owner: User, project: Project, pin: dict, payload: dict
) -> dict[str, Any]:
    async with app.state.sessionmaker() as db:
        project = await db.get(Project, project.id)
        if project is None or await _autonomy_stale(db, project, pin, payload):
            raise OutsideRefused(409, requests.OUT_OF_DATE)
        access = AgentAccess(OwnerScope(db, owner.id), project, owner, "owner", owner)
        shown = await _set(request_for(app), access, payload["mode"])
    return {"mode": shown["mode"]}


requests.register(CONNECT, _complete_connection, _connection_stale)
requests.register(AUTONOMY, _autonomy_as_owner, _autonomy_stale)
