"""The Studio's Connections API: the app catalogue, the owner's connections, the Composio
callback and custom (API-key or MCP) connections.

Everything is scoped to the signed-in owner; another owner's connection is a 404. Secrets
are never returned (`has_secret` says whether one is stored). Errors are plain sentences.
"""

import hashlib
import hmac
import logging
from typing import Annotated, Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy import delete

from zerolag.connections.composio import ComposioError
from zerolag.connections.custom import CustomError, build_connection
from zerolag.connections.models import Connection
from zerolag.connections.provider import ConnectionProvider
from zerolag.connections.service import provider_for, providers
from zerolag.http import require_json
from zerolag.ids import new_id
from zerolag.scoped import OwnerScope, owner_scope

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/connections", dependencies=[Depends(require_json)])

Scope = Annotated[OwnerScope, Depends(owner_scope)]

NOT_FOUND = "That connection isn't yours or no longer exists."
NOT_SET_UP = "App connections aren't set up on this Zerolag."
PAGE_SIZE = 24
MAX_PAGE_SIZE = 60


class ComposioConnect(BaseModel):
    app: str = Field(min_length=1, max_length=100)


class CustomConnect(BaseModel):
    kind: Literal["http", "mcp"]
    label: str = Field(min_length=1, max_length=80)
    base_url: str | None = Field(default=None, max_length=2000)
    url: str | None = Field(default=None, max_length=2000)
    auth_header: str | None = Field(default=None, max_length=100)
    auth_prefix: str | None = Field(default=None, max_length=50)
    secret: str | None = Field(default=None, max_length=4000)


def _dto(c: Connection) -> dict:
    return {
        "id": c.id,
        "provider": c.provider,
        "app": c.app,
        "label": c.label or c.app,
        "status": c.status,
        "has_secret": bool(c.secret_ciphertext),
        "created_at": c.created_at.isoformat() if c.created_at else None,
    }


def _composio(request: Request) -> ConnectionProvider | None:
    """Composio is present only when its key is set on this Zerolag."""
    return providers(request.app).get("composio")


# --- the signed state that rides the callback URL ----------------------------------------------


def _mac(request: Request, connection_id: str) -> str:
    s = request.app.state.settings
    key = s.zerolag_secret_key.get_secret_value() or s.composio_api_key.get_secret_value()
    msg = f"zl-connections-state:{connection_id}".encode()
    return hmac.new(key.encode(), msg, hashlib.sha256).hexdigest()[:32]


def sign_state(request: Request, connection_id: str) -> str:
    return f"{connection_id}.{_mac(request, connection_id)}"


def read_state(request: Request, state: str) -> str | None:
    """The connection id inside a state value, or None when it was not signed by us."""
    cid, _, mac = state.rpartition(".")
    if not cid or not hmac.compare_digest(_mac(request, cid), mac):
        return None
    return cid


def _callback_url(request: Request, connection_id: str) -> str:
    base = request.app.state.settings.public_base_url.rstrip("/")
    return f"{base}/api/connections/callback?state={quote(sign_state(request, connection_id))}"


# --- routes ---------------------------------------------------------------------------------


@router.get("")
async def list_connections(request: Request, scope: Scope) -> dict:
    rows = await scope.list(Connection, order_by=Connection.created_at.desc())
    return {"configured": _composio(request) is not None, "connections": [_dto(c) for c in rows]}


@router.get("/catalog")
async def catalog(
    request: Request, scope: Scope, query: str = "", cursor: str = "", limit: int = PAGE_SIZE
) -> dict:
    provider = _composio(request)
    if provider is None:
        return {"configured": False, "apps": [], "next_cursor": None}
    limit = max(1, min(limit, MAX_PAGE_SIZE))
    start = int(cursor) if cursor.isdigit() else 0
    try:
        found = await provider.list_apps(scope.owner_id, query.strip()[:100], start + limit + 1)
    except ComposioError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None
    more = len(found) > start + limit
    return {
        "configured": True,
        "apps": [
            {
                "slug": a.slug,
                "name": a.name,
                "logo_url": a.logo_url,
                "categories": a.categories,
                "auth": a.auth,
            }
            for a in found[start : start + limit]
        ],
        "next_cursor": str(start + limit) if more else None,
    }


@router.post("/composio")
async def connect_composio(body: ComposioConnect, request: Request, scope: Scope) -> dict:
    provider = _composio(request)
    if provider is None:
        raise HTTPException(status_code=404, detail=NOT_SET_UP)
    slug = body.app.strip().lower()
    conn_id = new_id("con")
    try:
        hits = await provider.list_apps(scope.owner_id, slug, 20)
        name = next((a.name for a in hits if a.slug == slug), slug)
        start = await provider.connect(scope.owner_id, slug, _callback_url(request, conn_id))
    except ComposioError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None
    if not start.redirect_url:
        raise HTTPException(
            status_code=502, detail="Composio didn't give a sign-in link. Try again."
        )
    scope.add(
        Connection(
            id=conn_id,
            provider="composio",
            app=slug,
            label=name,
            provider_ref=start.connection_id,
            status="pending",
        )
    )
    await scope.db.commit()
    return {"id": conn_id, "redirect_url": start.redirect_url}


@router.post("/custom", status_code=201)
async def add_custom(body: CustomConnect, scope: Scope) -> dict:
    def clean(v: str | None) -> str | None:
        return v.strip() if v and v.strip() else None

    if body.kind == "http":
        config = {
            "base_url": clean(body.base_url),
            "auth_header": clean(body.auth_header),
            # Kept as typed: "Bearer " has a trailing space, and "" sends the bare key.
            "auth_prefix": body.auth_prefix,
        }
    else:
        config = {"url": clean(body.url)}
    try:
        conn = build_connection(
            scope.owner_id,
            body.kind,
            body.label.strip(),
            {k: v for k, v in config.items() if v is not None},
            clean(body.secret),
        )
    except CustomError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    scope.add(conn)
    await scope.db.commit()
    return _dto(conn)


async def _owned(scope: OwnerScope, connection_id: str) -> Connection:
    conn = await scope.db.get(Connection, connection_id)
    if conn is None or conn.owner_id != scope.owner_id:
        raise HTTPException(status_code=404, detail=NOT_FOUND)
    return conn


async def _refresh(request: Request, scope: OwnerScope, conn: Connection) -> None:
    provider = provider_for(request.app, conn)
    if provider is None:
        raise HTTPException(status_code=409, detail=NOT_SET_UP)
    try:
        status = await provider.refresh_status(scope.owner_id, conn)
    except ComposioError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None
    conn.status = status  # type: ignore[assignment]
    if status == "active" and conn.provider == "composio":
        # A reconnect replaces the old, dead entry for the same app.
        await scope.db.execute(
            delete(Connection).where(
                Connection.owner_id == scope.owner_id,
                Connection.app == conn.app,
                Connection.provider == "composio",
                Connection.id != conn.id,
                Connection.status != "active",
            )
        )
    await scope.db.commit()


@router.get("/callback")
async def callback(request: Request, scope: Scope, state: str = "") -> RedirectResponse:
    """Where Composio sends the browser back. The signed state names the connection, and it
    must belong to the signed-in owner, so a tampered or borrowed link refreshes nothing."""
    cid = read_state(request, state)
    conn = await scope.db.get(Connection, cid) if cid else None
    if conn is None or conn.owner_id != scope.owner_id:
        return RedirectResponse("/integrations?failed=connection", status_code=303)
    app_slug = quote(conn.app)
    try:
        await _refresh(request, scope, conn)
    except HTTPException:
        return RedirectResponse(f"/integrations?failed={app_slug}", status_code=303)
    key = "connected" if conn.status == "active" else "failed"
    return RedirectResponse(f"/integrations?{key}={app_slug}", status_code=303)


@router.post("/{connection_id}/refresh")
async def refresh(connection_id: str, request: Request, scope: Scope) -> dict:
    conn = await _owned(scope, connection_id)
    await _refresh(request, scope, conn)
    return _dto(conn)


@router.delete("/{connection_id}", status_code=204)
async def disconnect(connection_id: str, request: Request, scope: Scope) -> None:
    conn = await _owned(scope, connection_id)
    provider = provider_for(request.app, conn)
    if provider is not None:
        try:
            await provider.disconnect(scope.owner_id, conn)
        except ComposioError:
            # Already revoked or unreachable: Zerolag still lets go of it.
            log.info("disconnect at the provider failed for %s", conn.id)
    await scope.db.delete(conn)
    await scope.db.commit()
