"""The gateway's HTTP application (ADR 0012, #137).

    GET    /healthz
    GET    /v1/whoami                 who the credential says you are
    POST   /v1/agents                 (owner, publisher) publish a version (#138)
    GET    /v1/agents                 the published agents, latest versions
    GET    /v1/agents/{id}            the latest version (?version= for another)
    PUT    /v1/agents/{id}/bindings   (owner, admin) which connection each connector uses
    GET    /v1/agents/{id}/bindings
    POST   /v1/api-keys               (admin, owner) a key, shown once
    GET    /v1/api-keys               (admin, owner) the tenant's keys, without secrets
    DELETE /v1/api-keys/{id}          (admin, owner) revoke one

Every authenticated request is audited (who, which credential, what, the status), and
every response carries an `X-Request-ID`. Errors use the canonical envelope:
`{"error": {"code", "message", "retryable"}}`, with no secrets or other tenants' details.
"""

# No `from __future__ import annotations` here: FastAPI resolves route annotations at
# runtime, including the `Me` dependency defined inside create_app.
import logging
import uuid
from datetime import timedelta
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from .identity import (
    ROLES,
    Authenticator,
    Identity,
    NotAuthenticated,
    NotAuthorized,
    create_key,
    list_keys,
    revoke_key,
)
from .registry import require

log = logging.getLogger("agent_gateway")


class GatewayError(Exception):
    def __init__(self, status: int, code: str, message: str, retryable: bool = False) -> None:
        super().__init__(message)
        self.status, self.code, self.message, self.retryable = status, code, message, retryable


def error(status: int, code: str, message: str, retryable: bool = False) -> JSONResponse:
    return JSONResponse(
        {"error": {"code": code, "message": message, "retryable": retryable}}, status_code=status
    )


class PublishRequest(BaseModel):
    spec: dict[str, Any]  # the agent spec, as JSON (YAML clients convert first)


class BindingsRequest(BaseModel):
    bindings: dict[str, str]  # spec connector name -> connection ID


class KeyRequest(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    roles: list[str] = Field(min_length=1)
    agents: list[str] | None = None
    connector_actions: list[str] | None = None
    act_as_creator: bool = False  # otherwise the key is a service, never a user
    expires_in_days: int | None = Field(default=None, ge=1, le=3650)


def create_app(
    authenticator: Authenticator | None = None,
    db: Any = None,
    *,
    registry: Any = None,
    lifespan: Any = None,
) -> FastAPI:
    """The app. The database and authenticator are on `app.state`: given here (tests), or
    set by `lifespan` at startup, on the server's own event loop (the service)."""
    app = FastAPI(
        title="Agent Builder",
        version="1",
        description="The gateway: identity, and the canonical execution API (ADR 0012).",
        lifespan=lifespan,
    )
    app.state.db = db
    app.state.authenticator = authenticator
    app.state.registry = registry

    @app.middleware("http")
    async def request_id_and_audit(request: Request, call_next):  # type: ignore[no-untyped-def]
        request.state.request_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex
        request.state.identity = None
        response = await call_next(request)
        response.headers["X-Request-ID"] = request.state.request_id
        identity: Identity | None = request.state.identity
        if identity is not None:
            await _audit(request.app.state.db, identity, request, response.status_code)
        return response

    @app.exception_handler(GatewayError)
    async def gateway_error(_: Request, exc: GatewayError) -> JSONResponse:
        return error(exc.status, exc.code, exc.message, exc.retryable)

    @app.exception_handler(NotAuthenticated)
    async def not_authenticated(_: Request, exc: NotAuthenticated) -> JSONResponse:
        response = error(401, "not_authenticated", str(exc))
        response.headers["WWW-Authenticate"] = "Bearer"
        return response

    @app.exception_handler(NotAuthorized)
    async def not_authorized(_: Request, exc: NotAuthorized) -> JSONResponse:
        return error(403, "not_authorized", str(exc))

    @app.exception_handler(RequestValidationError)
    async def invalid(_: Request, exc: RequestValidationError) -> JSONResponse:
        first = exc.errors()[0] if exc.errors() else {}
        where = ".".join(str(p) for p in first.get("loc", ()) if p != "body")
        return error(422, "invalid_input", f"{where}: {first.get('msg', 'invalid')}"[:300])

    async def identity(request: Request) -> Identity:
        found = await request.app.state.authenticator.authenticate(
            request.headers.get("Authorization")
        )
        request.state.identity = found
        return found

    Me = Annotated[Identity, Depends(identity)]

    @app.get("/healthz", include_in_schema=False)
    async def healthz() -> dict[str, Any]:
        return {"ok": True}

    @app.get("/v1/whoami")
    async def whoami(me: Me) -> dict[str, Any]:
        return {
            "tenant_id": me.tenant_id,
            "principal_id": me.principal_id,
            "kind": me.kind,
            "roles": sorted(me.roles),
            "credential": "oidc" if me.credential == "oidc" else "api_key",
            "agents": me.agents,
            "connector_actions": me.connector_actions,
        }

    @app.post("/v1/api-keys", status_code=201)
    async def new_key(body: KeyRequest, request: Request, me: Me) -> dict[str, Any]:
        require(me, "keys")
        try:
            made = await create_key(
                request.app.state.db,
                me,
                name=body.name,
                roles=body.roles,
                agents=body.agents,
                connector_actions=body.connector_actions,
                act_as_creator=body.act_as_creator,
                expires_in=timedelta(days=body.expires_in_days) if body.expires_in_days else None,
            )
        except ValueError as exc:
            raise GatewayError(422, "invalid_input", str(exc)) from None
        return {"id": made.id, "key": made.key, "note": "Store this key now: it isn't shown again."}

    @app.get("/v1/api-keys")
    async def keys(request: Request, me: Me) -> dict[str, Any]:
        require(me, "keys")
        return {"keys": await list_keys(request.app.state.db, me.tenant_id)}

    @app.delete("/v1/api-keys/{key_id}")
    async def revoke(key_id: str, request: Request, me: Me) -> dict[str, Any]:
        require(me, "keys")
        try:
            uuid.UUID(key_id)
        except ValueError:
            raise GatewayError(404, "not_found", "no such key") from None
        if not await revoke_key(request.app.state.db, me.tenant_id, key_id):
            raise GatewayError(404, "not_found", "no such key, or it's already revoked")
        return {"revoked": key_id}

    from .registry import AgentNotFound, AlreadyPublished, BindingRefused, PublishRefused

    @app.exception_handler(PublishRefused)
    async def refused(_: Request, exc: PublishRefused) -> JSONResponse:
        response = error(422, "invalid_input", str(exc))
        if exc.issues:
            body = {"error": {"code": "invalid_input", "message": str(exc), "retryable": False,
                              "issues": exc.issues}}  # fmt: skip
            response = JSONResponse(body, status_code=422)
        return response

    @app.exception_handler(AlreadyPublished)
    async def published_already(_: Request, exc: AlreadyPublished) -> JSONResponse:
        return error(409, "invalid_input", f"{exc}: publish a new version")

    @app.exception_handler(AgentNotFound)
    async def no_agent(_: Request, exc: AgentNotFound) -> JSONResponse:
        return error(404, "not_found", str(exc))

    @app.exception_handler(BindingRefused)
    async def bad_binding(_: Request, exc: BindingRefused) -> JSONResponse:
        return error(422, "connection_required", str(exc))

    @app.post("/v1/agents", status_code=201)
    async def publish(body: PublishRequest, request: Request, me: Me) -> dict[str, Any]:
        published = await request.app.state.registry.publish(me, body.spec)
        return published.public()

    @app.get("/v1/agents")
    async def agents(request: Request, me: Me) -> dict[str, Any]:
        return {"agents": await request.app.state.registry.list(me)}

    @app.get("/v1/agents/{agent_id}")
    async def agent(
        agent_id: str, request: Request, me: Me, version: str | None = None
    ) -> dict[str, Any]:
        found = await request.app.state.registry.get(me, agent_id, version)
        return {**found.public(), "spec": found.spec}

    @app.put("/v1/agents/{agent_id}/bindings")
    async def bind(
        agent_id: str, body: BindingsRequest, request: Request, me: Me
    ) -> dict[str, Any]:
        done = await request.app.state.registry.set_bindings(me, agent_id, body.bindings)
        return {"agent_id": agent_id, "bindings": done}

    @app.get("/v1/agents/{agent_id}/bindings")
    async def bindings(agent_id: str, request: Request, me: Me) -> dict[str, Any]:
        found = await request.app.state.registry.bindings(me, agent_id)
        return {"agent_id": agent_id, "bindings": found}

    app.state.roles = ROLES
    return app


async def _audit(db: Any, identity: Identity, request: Request, status: int) -> None:
    try:
        async with db.tenant(identity.tenant_id) as conn:
            await conn.execute(
                """INSERT INTO audit_events (tenant_id, principal_id, principal_kind, credential,
                       method, path, status, request_id)
                   VALUES (app_tenant(), $1, $2, $3, $4, $5, $6, $7)""",
                identity.principal_id,
                identity.kind,
                identity.credential,
                request.method,
                request.url.path[:500],
                status,
                request.state.request_id[:100],
            )
    except Exception:  # the request happened; never lose it silently
        log.exception("couldn't record the audit event for %s", request.state.request_id)
