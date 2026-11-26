"""The gateway's HTTP application (ADR 0012, #137).

    GET    /healthz
    GET    /v1/whoami                 who the credential says you are
    POST   /v1/agents                 (owner, publisher) publish a version (#138)
    GET    /v1/agents                 the published agents, latest versions
    GET    /v1/agents/{id}            the latest version (?version= for another)
    PUT    /v1/agents/{id}/bindings   (owner, admin) which connection each connector uses
    GET    /v1/agents/{id}/bindings
    POST   /v1/agents/{id}/runs       create_run (Idempotency-Key; 201 settled, 202 started)
    GET    /v1/runs                   list_runs: your own, or every run for operators
    GET    /v1/runs/{id}              get_run: status, reason, deadline, pending, charges
    GET    /v1/runs/{id}/result       get_result (202 while it's still going)
    POST   /v1/runs/{id}/cancel       cancel_run
    POST   /v1/runs/{id}/approvals/{instance}   resume_run: decide an approval
    POST   /v1/runs/{id}/signals/{instance}     resume_run: deliver a wait's signal
    GET    /v1/connectors             what can be connected: the catalog's connectors
    POST   /v1/connections            connect: an OAuth sign-in to start, or an API key (#216)
    POST   /v1/connections/callback   finish a sign-in: the provider's state and code
    GET    /v1/connections            yours, and the shared ones you may use (all, for admins)
    GET    /v1/connections/{id}
    POST   /v1/connections/{id}/reauthorize   sign in again (after needs_reauth)
    DELETE /v1/connections/{id}       revoke: at the provider too, where it supports it
    GET    /v1/memories               what agents remember about you (?agent=)
    POST   /v1/memories/{id}/confirm  let agents use a pending memory
    PATCH  /v1/memories/{id}          correct it
    DELETE /v1/memories/{id}          delete it; DELETE /v1/memories (?agent=) forgets all
    GET    /v1/memories/summary       (owner, admin) counts by agent and category, no content
    POST   /v1/agents/{id}/conversations   a conversation with a chat agent (ADR 0020)
    POST   /v1/conversations/{id}/messages one message: one run, given the history (?wait=)
    GET    /v1/conversations/{id}/stream   server-sent events: each reply as it's written
    GET    /v1/conversations[/{id}]   yours (and one's messages); /summary: counts, for admins
    DELETE /v1/conversations/{id}     yours, with its transcript
    GET    /v1/knowledge/sources      the sources you may read (all of them, for admins)
    POST   /v1/knowledge/sources      (owner, admin) a source, and who may read it
    GET    /v1/knowledge/sources/{id} with its documents' versions and their ingestion
    PUT    /v1/knowledge/sources/{id}/access     (owner, admin)
    POST   /v1/knowledge/sources/{id}/documents  (owner, admin) the file as the body
    DELETE /v1/knowledge/sources/{id} (owner, admin) unserved at once, then removed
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

from fastapi import Depends, FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

from .identity import (
    ROLES,
    Authenticator,
    Identity,
    NotAuthenticated,
    NotAuthorized,
    create_key,
    list_keys,
    list_members,
    revoke_key,
    set_removed,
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


class ReleaseRequest(BaseModel):
    stable_version: str = Field(min_length=1, max_length=64)
    canary_version: str | None = Field(default=None, min_length=1, max_length=64)
    canary_percent: int = Field(default=0, ge=0, le=100)


class BindingsRequest(BaseModel):
    bindings: dict[str, str]  # spec connector name -> connection ID


def caller_of(identity: Identity) -> str:
    """Whose bucket a request takes from: the API key itself, or the member."""
    if identity.credential != "oidc":
        return f"key:{identity.credential}"
    return f"user:{identity.principal_id}"


class BuilderMessage(BaseModel):
    text: str = Field(min_length=1, max_length=8000)


class BuilderPublish(BaseModel):
    confirm: str = Field(min_length=1, max_length=100)  # the grants_digest the user confirmed


class WebhookRequest(BaseModel):
    url: str = Field(min_length=8, max_length=2000)
    events: list[str] = Field(min_length=1)
    # The run's output, error details and an approval's payload: only if asked for.
    include_output: bool = False


class RunRequest(BaseModel):
    input: dict[str, Any]


class ApprovalRequest(BaseModel):
    decision: str = Field(pattern="^(approved|rejected)$")
    # The hash of the action you were shown (get_run's pending[].payload_hash): a
    # decision applies only to that exact action.
    payload_hash: str = Field(min_length=1, max_length=200)
    role: str | None = None  # which of your approver roles you decide in


class SignalBody(BaseModel):
    signal: str = Field(min_length=1, max_length=200)
    payload: dict[str, Any] | None = None


class MemoryCorrection(BaseModel):
    content: str = Field(min_length=1, max_length=2000)


class SourceRequest(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    key: str | None = Field(default=None, max_length=63)  # a stable name specs can use
    everyone: bool = False
    readers: list[str] = Field(default_factory=list, max_length=1000)


class AccessRequest(BaseModel):
    everyone: bool = False
    readers: list[str] = Field(default_factory=list, max_length=1000)


class ConnectionRequest(BaseModel):
    connector: str = Field(min_length=1, max_length=64)
    display_name: str = Field(min_length=1, max_length=200)
    shared: bool = False  # owners and admins: for the tenant, or `shared_with` only
    shared_with: list[str] | None = Field(default=None, max_length=1000)
    scopes: list[str] | None = None  # the catalog's default scopes, if left out
    # An API-key connector's key ({"api_key": ...}): written to OpenBao, never shown again.
    credential: dict[str, str] | None = Field(default=None, repr=False)


class ConnectionCallback(BaseModel):
    state: str = Field(min_length=1, max_length=512)
    code: str = Field(min_length=1, max_length=4096, repr=False)


class KeyRequest(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    roles: list[str] = Field(min_length=1)
    agents: list[str] | None = None
    connector_actions: list[str] | None = None
    act_as_creator: bool = False  # otherwise the key is a service, never a user
    approver_roles: list[str] | None = None  # some of the creator's, for approvals
    expires_in_days: int | None = Field(default=None, ge=1, le=3650)


def create_app(
    authenticator: Authenticator | None = None,
    db: Any = None,
    *,
    registry: Any = None,
    runs: Any = None,
    callers: Any = None,  # platform_db.callers.CallerLimits: requests a minute (#140)
    webhooks: Any = None,  # hooks.Webhooks (#142)
    connections: Any = None,  # connections.Connections (#216)
    memories: Any = None,  # memory.Memories (#219)
    knowledge: Any = None,  # knowledge.Knowledge (#219)
    builder: Any = None,  # builder.BuilderSessions (#162)
    triggers: Any = None,  # triggers.Triggers (ADR 0018, #241)
    files: Any = None,  # files.Files (ADR 0019, #244)
    conversations: Any = None,  # conversations.Conversations (ADR 0020, #250)
    mcp: Any = None,  # mcp.McpAdapter: POST /mcp (ADR 0015, #187)
    a2a: Any = None,  # a2a.A2AAdapter: /a2a/agents/{id} (ADR 0016, #205)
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
    app.state.runs = runs
    app.state.callers = callers
    app.state.webhooks = webhooks
    app.state.connections = connections
    app.state.memories = memories
    app.state.knowledge = knowledge
    app.state.builder = builder
    app.state.triggers = triggers
    app.state.files = files
    app.state.conversations = conversations
    if mcp is not None:
        from .mcp import install

        install(app, mcp)
    if a2a is not None:
        from .a2a import install as install_a2a

        install_a2a(app, a2a)

    @app.middleware("http")
    async def request_id_and_audit(request: Request, call_next):  # type: ignore[no-untyped-def]
        from opentelemetry.trace import SpanKind

        from agent_telemetry import annotate, current_trace_id, done, extract, serving, tracer

        request.state.request_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex
        request.state.identity = None
        # One trace from here through the run (#38); the caller's, if it sent one.
        with tracer("agent-gateway").start_as_current_span(
            f"{request.method} {request.url.path}",
            context=extract(request.headers),
            kind=SpanKind.SERVER,
        ) as span:
            token = serving(span)
            try:
                response = await call_next(request)
            finally:
                done(token)
            route = request.scope.get("route")
            if route is not None:  # the template, not the path: no IDs in span names
                span.update_name(f"{request.method} {route.path}")
            identity: Identity | None = request.state.identity
            annotate(
                http__request__method=request.method,
                http__route=getattr(route, "path", None),
                http__response__status_code=response.status_code,
                request__id=request.state.request_id,
                tenant__id=identity.tenant_id if identity else None,
                principal__kind=identity.kind if identity else None,
                auth__method=(
                    None if identity is None else "oidc" if identity.credential == "oidc" else "key"
                ),
            )
            trace_id = current_trace_id()
        response.headers["X-Request-ID"] = request.state.request_id
        if trace_id:
            response.headers["X-Trace-ID"] = trace_id  # for support: find the run's trace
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
        callers = request.app.state.callers
        if callers is not None:  # every caller's own bucket: a key, or a member
            await callers.take(found.tenant_id, caller_of(found))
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
            "approver_roles": sorted(me.approver_roles),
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
                approver_roles=body.approver_roles,
                expires_in=timedelta(days=body.expires_in_days) if body.expires_in_days else None,
            )
        except ValueError as exc:
            raise GatewayError(422, "invalid_input", str(exc)) from None
        return {"id": made.id, "key": made.key, "note": "Store this key now: it isn't shown again."}

    @app.get("/v1/members")
    async def members(request: Request, me: Me) -> dict[str, Any]:
        require(me, "members")
        return {"members": await list_members(request.app.state.db, me.tenant_id)}

    @app.delete("/v1/members/{principal_id}")
    async def remove_member(principal_id: str, request: Request, me: Me) -> dict[str, Any]:
        """Their sign-ins and acting keys stop at once; their runs at the next recheck."""
        require(me, "members")
        try:
            found = await set_removed(request.app.state.db, me, principal_id, removed=True)
        except ValueError as exc:
            raise GatewayError(422, "invalid_input", str(exc)) from None
        if not found:
            raise GatewayError(404, "not_found", "no such member")
        return {"principal_id": principal_id, "removed": True}

    @app.post("/v1/members/{principal_id}/reinstate")
    async def reinstate_member(principal_id: str, request: Request, me: Me) -> dict[str, Any]:
        require(me, "members")
        if not await set_removed(request.app.state.db, me, principal_id, removed=False):
            raise GatewayError(404, "not_found", "no such member")
        return {"principal_id": principal_id, "removed": False}

    from .builder import GrantsChanged, SessionClosed, SessionNotFound, TurnPending

    @app.exception_handler(GrantsChanged)
    async def grants_changed(_: Request, exc: GrantsChanged) -> JSONResponse:
        body = {
            "code": "invalid_input",
            "message": str(exc),
            "retryable": False,
            "grants_digest": exc.digest,
        }  # what to show, and confirm, now
        return JSONResponse({"error": body}, status_code=409)

    @app.exception_handler(SessionNotFound)
    async def no_session(_: Request, exc: SessionNotFound) -> JSONResponse:
        return error(404, "not_found", "no such builder session")

    @app.exception_handler(SessionClosed)
    async def session_closed(_: Request, exc: SessionClosed) -> JSONResponse:
        return error(409, "invalid_input", str(exc))

    @app.exception_handler(TurnPending)
    async def turn_pending(_: Request, exc: TurnPending) -> JSONResponse:
        return JSONResponse(exc.view, status_code=202, headers={"Location": exc.view["status_url"]})

    @app.post("/v1/builder/sessions", status_code=201)
    async def new_session(request: Request, me: Me) -> dict[str, Any]:
        """(owner, publisher) Start describing an agent."""
        return await request.app.state.builder.create(me)

    @app.get("/v1/builder/sessions")
    async def sessions(request: Request, me: Me) -> dict[str, Any]:
        return {"sessions": await request.app.state.builder.list(me)}

    @app.get("/v1/builder/sessions/{session_id}")
    async def session(session_id: str, request: Request, me: Me) -> dict[str, Any]:
        return await request.app.state.builder.get(me, session_id)

    @app.post("/v1/builder/sessions/{session_id}/messages")
    async def say(
        session_id: str, body: BuilderMessage, request: Request, me: Me
    ) -> dict[str, Any]:
        """One turn: the builder's questions, or its draft and its checks (202 if slow)."""
        return await request.app.state.builder.message(me, session_id, body.text)

    @app.post("/v1/builder/sessions/{session_id}/publish", status_code=201)
    async def publish_draft(
        session_id: str, body: BuilderPublish, request: Request, me: Me
    ) -> dict[str, Any]:
        """The draft, as a new version, through the usual publishing, once the user has
        confirmed its permissions (`confirm`: the session's `grants_digest`)."""
        return await request.app.state.builder.publish(me, session_id, body.confirm)

    @app.post("/v1/builder/sessions/{session_id}/close")
    async def close_session(session_id: str, request: Request, me: Me) -> dict[str, Any]:
        return await request.app.state.builder.close(me, session_id)

    from .hooks import WebhookNotFound, WebhookRefused

    @app.exception_handler(WebhookRefused)
    async def bad_webhook(_: Request, exc: WebhookRefused) -> JSONResponse:
        return error(422, "invalid_input", str(exc))

    @app.exception_handler(WebhookNotFound)
    async def no_webhook(_: Request, exc: WebhookNotFound) -> JSONResponse:
        return error(404, "not_found", "no such webhook")

    @app.post("/v1/webhooks", status_code=201)
    async def new_webhook(body: WebhookRequest, request: Request, me: Me) -> dict[str, Any]:
        made = await request.app.state.webhooks.create(
            me, url=body.url, events=body.events, include_output=body.include_output
        )
        return {**made, "note": "Store this signing secret now: it isn't shown again."}

    @app.get("/v1/webhooks")
    async def webhooks(request: Request, me: Me) -> dict[str, Any]:
        return {"webhooks": await request.app.state.webhooks.list(me)}

    @app.delete("/v1/webhooks/{webhook_id}")
    async def delete_webhook(webhook_id: str, request: Request, me: Me) -> dict[str, Any]:
        await request.app.state.webhooks.delete(me, webhook_id)
        return {"id": webhook_id, "deleted": True}

    @app.get("/v1/webhooks/{webhook_id}/deliveries")
    async def deliveries(
        webhook_id: str, request: Request, me: Me, limit: int = 50
    ) -> dict[str, Any]:
        if not 1 <= limit <= 100:
            raise GatewayError(422, "invalid_input", "limit must be between 1 and 100")
        found = await request.app.state.webhooks.deliveries(me, webhook_id, limit=limit)
        return {"deliveries": found}

    from .connections import ConnectionRefused

    @app.exception_handler(ConnectionRefused)
    async def connection_refused(_: Request, exc: ConnectionRefused) -> JSONResponse:
        code = {
            "not_found": "not_found",
            "not_permitted": "not_authorized",
            "authorization_invalid": "invalid_input",
            "invalid": "invalid_input",
            "not_usable": "connection_required",
            "app_missing": "connection_required",
            "provider_error": "connector_error",
        }.get(exc.code, "invalid_input")
        return error(exc.status, code, str(exc))

    def _connections(request: Request) -> Any:
        found = request.app.state.connections
        if found is None:
            raise GatewayError(503, "unavailable", "connections aren't set up on this gateway")
        return found

    @app.get("/v1/connectors")
    async def connectors(request: Request, me: Me) -> dict[str, Any]:
        return {"connectors": _connections(request).connectors(me)}

    @app.post("/v1/connections", status_code=201)
    async def connect(body: ConnectionRequest, request: Request, me: Me) -> dict[str, Any]:
        """An OAuth connector answers `authorize_url`: send the person there. They come
        back to the deployment's callback page, which posts to /v1/connections/callback."""
        return await _connections(request).create(
            me,
            connector=body.connector,
            display_name=body.display_name,
            shared=body.shared,
            shared_with=body.shared_with,
            scopes=body.scopes,
            credential=body.credential,
        )

    @app.post("/v1/connections/callback")
    async def connection_callback(
        body: ConnectionCallback, request: Request, me: Me
    ) -> dict[str, Any]:
        return await _connections(request).complete(me, state=body.state, code=body.code)

    @app.get("/v1/connections")
    async def list_connections(
        request: Request, me: Me, connector: str | None = None
    ) -> dict[str, Any]:
        return {"connections": await _connections(request).list(me, connector)}

    @app.get("/v1/connections/{connection_id}")
    async def get_connection(connection_id: str, request: Request, me: Me) -> dict[str, Any]:
        return await _connections(request).get(me, connection_id)

    @app.post("/v1/connections/{connection_id}/reauthorize")
    async def reauthorize_connection(
        connection_id: str, request: Request, me: Me
    ) -> dict[str, Any]:
        return await _connections(request).reauthorize(me, connection_id)

    @app.delete("/v1/connections/{connection_id}")
    async def revoke_connection(connection_id: str, request: Request, me: Me) -> dict[str, Any]:
        return await _connections(request).revoke(me, connection_id)

    from .knowledge import KnowledgeRefused
    from .memory import MemoryRefused

    @app.exception_handler(MemoryRefused)
    async def memory_refused(_: Request, exc: MemoryRefused) -> JSONResponse:
        return error(exc.status, exc.code, str(exc))

    @app.exception_handler(KnowledgeRefused)
    async def knowledge_refused(_: Request, exc: KnowledgeRefused) -> JSONResponse:
        return error(exc.status, exc.code, str(exc))

    def _state(request: Request, name: str) -> Any:
        found = getattr(request.app.state, name, None)
        if found is None:
            raise GatewayError(503, "unavailable", f"{name} isn't set up on this gateway")
        return found

    @app.get("/v1/memories")
    async def my_memories(request: Request, me: Me, agent: str | None = None) -> dict[str, Any]:
        return {"memories": await _state(request, "memories").mine(me, agent)}

    @app.get("/v1/memories/summary")
    async def memory_summary(request: Request, me: Me) -> dict[str, Any]:
        return {"summary": await _state(request, "memories").summary(me)}

    @app.post("/v1/memories/{memory_id}/confirm")
    async def confirm_memory(memory_id: str, request: Request, me: Me) -> dict[str, Any]:
        return await _state(request, "memories").confirm(me, memory_id)

    @app.patch("/v1/memories/{memory_id}")
    async def correct_memory(
        memory_id: str, body: MemoryCorrection, request: Request, me: Me
    ) -> dict[str, Any]:
        return await _state(request, "memories").correct(me, memory_id, body.content)

    @app.delete("/v1/memories/{memory_id}")
    async def delete_memory(memory_id: str, request: Request, me: Me) -> dict[str, Any]:
        await _state(request, "memories").delete(me, memory_id)
        return {"id": memory_id, "deleted": True}

    @app.delete("/v1/memories")
    async def forget_memories(request: Request, me: Me, agent: str | None = None) -> dict[str, Any]:
        return {"deleted": await _state(request, "memories").forget(me, agent)}

    @app.get("/v1/knowledge/sources")
    async def knowledge_sources(request: Request, me: Me) -> dict[str, Any]:
        return {"sources": await _state(request, "knowledge").list(me)}

    @app.post("/v1/knowledge/sources", status_code=201)
    async def new_source(body: SourceRequest, request: Request, me: Me) -> dict[str, Any]:
        return await _state(request, "knowledge").create(
            me, name=body.name, key=body.key, everyone=body.everyone, readers=body.readers
        )

    @app.get("/v1/knowledge/sources/{source_id}")
    async def knowledge_source(source_id: str, request: Request, me: Me) -> dict[str, Any]:
        return await _state(request, "knowledge").get(me, source_id)

    @app.put("/v1/knowledge/sources/{source_id}/access")
    async def source_access(
        source_id: str, body: AccessRequest, request: Request, me: Me
    ) -> dict[str, Any]:
        return await _state(request, "knowledge").set_access(
            me, source_id, everyone=body.everyone, readers=body.readers
        )

    # --- files (ADR 0019, #244) ---------------------------------------------------------

    from agent_worker.files import FileRefused

    from .files import FileNotFound, FileNotReady

    @app.exception_handler(FileNotFound)
    async def no_file(_: Request, exc: FileNotFound) -> JSONResponse:
        return error(404, "not_found", f"no file {exc}")

    @app.exception_handler(FileNotReady)
    async def file_not_ready(_: Request, exc: FileNotReady) -> JSONResponse:
        return error(409, "invalid_input", str(exc), retryable="scanning" in str(exc))

    from .files import FilesRefused

    @app.exception_handler(FilesRefused)
    async def run_file_refused(_: Request, exc: FilesRefused) -> JSONResponse:
        return error(422, "invalid_input", str(exc))

    @app.exception_handler(FileRefused)
    async def file_refused(_: Request, exc: FileRefused) -> JSONResponse:
        return error(415, "invalid_input", str(exc))

    # --- conversations (ADR 0020, #250) --------------------------------------------------

    from platform_db.conversations import ConversationBusy

    from .conversations import ConversationNotFound, NotAChatAgent

    @app.exception_handler(ConversationNotFound)
    async def no_conversation(_: Request, exc: ConversationNotFound) -> JSONResponse:
        return error(404, "not_found", f"no conversation {exc}")

    @app.exception_handler(NotAChatAgent)
    async def not_chat(_: Request, exc: NotAChatAgent) -> JSONResponse:
        return error(422, "invalid_input", str(exc))

    @app.exception_handler(ConversationBusy)
    async def busy(_: Request, exc: ConversationBusy) -> JSONResponse:
        body = {"error": {"code": "conversation_busy", "message": str(exc), "retryable": True,
                          "run": exc.run_id, "status_url": f"/v1/runs/{exc.run_id}"}}  # fmt: skip
        return JSONResponse(body, status_code=409)

    class NewConversation(BaseModel):
        context_id: str | None = Field(default=None, min_length=1, max_length=200)

    class ChatMessage(BaseModel):
        message: str = Field(min_length=1, max_length=8000)

    @app.post("/v1/agents/{agent_id}/conversations", status_code=201)
    async def start_conversation(
        agent_id: str, request: Request, me: Me, body: NewConversation | None = None,
        version: str | None = None,
    ) -> dict[str, Any]:  # fmt: skip
        channel = "ui" if request.headers.get("x-agent-builder-client") == "ui" else "api"
        return await _state(request, "conversations").start(
            me, agent_id, channel=channel, version=version,
            context_id=body.context_id if body else None,
        )  # fmt: skip

    @app.post("/v1/conversations/{conversation_id}/messages", status_code=201)
    async def send_message(
        conversation_id: str, body: ChatMessage, request: Request, me: Me,
        wait: float | None = Query(default=None, ge=0, le=120),
    ) -> dict[str, Any]:  # fmt: skip
        """One message: one run, with the conversation so far. 201 with the run when it
        ends in time (`wait`, seconds: by default the usual budget), else 202; the reply
        joins the conversation when the run ends. Follow it on `/stream`."""
        return await _state(request, "conversations").send(me, conversation_id, body.message,
                                                           wait=wait)  # fmt: skip

    @app.get("/v1/conversations/{conversation_id}/stream")
    async def stream_conversation(conversation_id: str, request: Request, me: Me) -> Any:
        """Server-sent events: each reply's text as it's written, then the reply as kept
        (ADR 0020 §6). Open it before sending a message, to see the reply from its start."""
        from fastapi.responses import StreamingResponse

        from .conversations import stream_replies

        conversations = _state(request, "conversations")
        events = stream_replies(conversations, conversations.streams, me, conversation_id)
        first = await events.__anext__()  # the owner's check happens here, before 200

        async def body() -> Any:
            yield first
            async for chunk in events:
                yield chunk

        return StreamingResponse(body(), media_type="text/event-stream", headers={
            "Cache-Control": "no-store", "X-Accel-Buffering": "no"})  # fmt: skip

    @app.get("/v1/conversations")
    async def list_conversations(request: Request, me: Me) -> dict[str, Any]:
        return {"conversations": await _state(request, "conversations").list(me)}

    @app.get("/v1/conversations/summary")
    async def conversations_summary(request: Request, me: Me) -> dict[str, Any]:
        """Owners and admins: how many, never what they say."""
        return await _state(request, "conversations").summary(me)

    @app.get("/v1/conversations/{conversation_id}")
    async def get_conversation(conversation_id: str, request: Request, me: Me) -> dict[str, Any]:
        return await _state(request, "conversations").get(me, conversation_id)

    @app.delete("/v1/conversations/{conversation_id}", status_code=204)
    async def delete_conversation(conversation_id: str, request: Request, me: Me) -> Response:
        await _state(request, "conversations").delete(me, conversation_id)
        return Response(status_code=204)

    @app.post("/v1/files", status_code=201)
    async def upload_file(request: Request, me: Me, filename: str | None = None) -> dict[str, Any]:
        """The file is the request body, with its Content-Type; `?filename=` names it. It's
        scanned before any run can use it: follow its `state`."""
        files = _state(request, "files")
        declared = request.headers.get("content-length")
        too_big = f"files are at most {files.max_bytes} bytes"
        if declared and declared.isdigit() and int(declared) > files.max_bytes:
            raise GatewayError(413, "invalid_input", too_big)
        data = bytearray()
        async for part in request.stream():
            data += part
            if len(data) > files.max_bytes:
                raise GatewayError(413, "invalid_input", too_big)
        return await files.upload(
            me, bytes(data), filename=filename, media_type=request.headers.get("content-type")
        )

    @app.get("/v1/files")
    async def list_files(request: Request, me: Me) -> dict[str, Any]:
        """Your uploads (everyone's, for owners and admins), newest first."""
        return {"files": await _state(request, "files").list(me)}

    @app.get("/v1/files/{file_id}")
    async def get_file(file_id: str, request: Request, me: Me) -> dict[str, Any]:
        return await _state(request, "files").get(me, file_id)

    @app.get("/v1/files/{file_id}/content")
    async def file_content(file_id: str, request: Request, me: Me) -> Response:
        """The file, as an attachment: never shown inline (an uploaded HTML page can't run
        as this site), never sniffed."""
        from urllib.parse import quote

        row, data = await _state(request, "files").content(me, file_id)
        return Response(
            content=data,
            media_type=row.media_type,
            headers={
                "Content-Disposition": f"attachment; filename*=UTF-8''{quote(row.name)}",
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "private, no-store",
                "Content-Security-Policy": "default-src 'none'; sandbox",
            },
        )

    @app.delete("/v1/files/{file_id}", status_code=204)
    async def delete_file(file_id: str, request: Request, me: Me) -> Response:
        await _state(request, "files").delete(me, file_id)
        return Response(status_code=204)

    @app.post("/v1/knowledge/sources/{source_id}/documents", status_code=202)
    async def upload_document(
        source_id: str, request: Request, me: Me, filename: str | None = None
    ) -> dict[str, Any]:
        """The document is the request body, with its Content-Type. Ingestion goes on
        after the answer: follow the version's status on the source."""
        knowledge = _state(request, "knowledge")
        declared = request.headers.get("content-length")
        if declared and declared.isdigit() and int(declared) > knowledge.max_bytes:
            raise GatewayError(
                413, "invalid_input", f"documents are at most {knowledge.max_bytes} bytes"
            )
        data = bytearray()
        async for part in request.stream():
            data += part
            if len(data) > knowledge.max_bytes:
                raise GatewayError(
                    413, "invalid_input", f"documents are at most {knowledge.max_bytes} bytes"
                )
        return await knowledge.upload(
            me, source_id, bytes(data), filename=filename,
            media_type=request.headers.get("content-type"),
        )  # fmt: skip

    @app.delete("/v1/knowledge/sources/{source_id}", status_code=202)
    async def delete_source(source_id: str, request: Request, me: Me) -> dict[str, Any]:
        return await _state(request, "knowledge").delete(me, source_id)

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

    from .registry import (
        AgentNotFound,
        AlreadyPublished,
        BindingRefused,
        PackageBuildFailed,
        PublishRefused,
    )

    @app.exception_handler(PackageBuildFailed)
    async def not_built(_: Request, exc: PackageBuildFailed) -> JSONResponse:
        return error(503, "unavailable", f"{exc}; nothing was published: try again", retryable=True)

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

    @app.delete("/v1/agents/{agent_id}")
    async def unpublish(
        agent_id: str, request: Request, me: Me, cancel_runs: bool = False
    ) -> dict[str, Any]:
        """(owner, admin, publisher; #276) Take the agent offline. New runs, MCP calls,
        A2A messages and conversation turns are refused, and it leaves MCP's tools and
        A2A's cards; its triggers are paused and their schedules removed. Runs already
        going finish, unless `cancel_runs` (which needs the `cancel` role). Its versions,
        runs and files stay until retention. Publishing the same spec again brings it
        back; its triggers then wait to be turned on again."""
        from .registry import require

        registry, runs = request.app.state.registry, request.app.state.runs
        if cancel_runs:
            require(me, "cancel", agent_id=agent_id)  # before anything is changed
        versions = await registry.unpublish(me, agent_id)
        stopped = 0
        if request.app.state.triggers is not None:
            stopped = await request.app.state.triggers.stop(
                me.tenant_id, agent_id, f"{agent_id} was unpublished by {me.principal_id}"
            )
        going: list[str] = []
        if runs is not None:
            for status in ("running", "waiting"):
                cursor = None
                while True:
                    page, cursor = await runs.index.search(
                        me.tenant_id, agent_id=agent_id, status=status, limit=200, cursor=cursor
                    )
                    going += [r.execution_id for r in page]
                    if cursor is None:
                        break
        cancelled = 0
        if cancel_runs and runs is not None:
            for execution_id in going:
                try:
                    await runs.cancel(me, execution_id)
                    cancelled += 1
                except Exception:  # one that ended meanwhile, or can't be reached
                    log.warning("couldn't cancel %s while unpublishing", execution_id)
        return {
            "agent_id": agent_id,
            "status": "unpublished",
            "versions": versions,
            "triggers_paused": stopped,
            "runs_in_flight": len(going) - cancelled,
            "runs_cancelled": cancelled,
        }

    from .registry import ReleaseRefused

    @app.exception_handler(ReleaseRefused)
    async def bad_release(_: Request, exc: ReleaseRefused) -> JSONResponse:
        return error(422, "invalid_input", str(exc))

    async def with_outcomes(
        request: Request, me: Identity, release: dict[str, Any]
    ) -> dict[str, Any]:
        runs = request.app.state.runs
        if runs is not None:  # how each version's runs went, to judge a canary by
            release["outcomes_24h"] = await runs.index.outcomes(me.tenant_id, release["agent_id"])
        return release

    @app.get("/v1/agents/{agent_id}/release")
    async def release(agent_id: str, request: Request, me: Me) -> dict[str, Any]:
        found = await request.app.state.registry.release(me, agent_id)
        return await with_outcomes(request, me, found)

    @app.put("/v1/agents/{agent_id}/release")
    async def set_release(
        agent_id: str, body: ReleaseRequest, request: Request, me: Me
    ) -> dict[str, Any]:
        """(owner, publisher) The stable version, and optionally a canary's share."""
        done = await request.app.state.registry.set_release(
            me,
            agent_id,
            stable_version=body.stable_version,
            canary_version=body.canary_version,
            canary_percent=body.canary_percent,
        )
        await follow_release(request, me, agent_id)
        return await with_outcomes(request, me, done)

    @app.post("/v1/agents/{agent_id}/release/promote")
    async def promote(agent_id: str, request: Request, me: Me) -> dict[str, Any]:
        done = await request.app.state.registry.promote(me, agent_id)
        await follow_release(request, me, agent_id)
        return await with_outcomes(request, me, done)

    @app.post("/v1/agents/{agent_id}/release/rollback")
    async def rollback(agent_id: str, request: Request, me: Me) -> dict[str, Any]:
        """New runs all get the stable version; runs on the canary finish on it."""
        done = await request.app.state.registry.rollback(me, agent_id)
        await follow_release(request, me, agent_id)
        return await with_outcomes(request, me, done)

    async def follow_release(request: Request, me: Identity, agent_id: str) -> None:
        """Triggers fire the stable version as it declares them (ADR 0018 §8)."""
        if request.app.state.triggers is not None:
            await request.app.state.triggers.follow_release(me, agent_id)

    # --- triggers (ADR 0018, #241) -------------------------------------------------------

    from .triggers import TriggerNotFound, TriggerRefused

    @app.exception_handler(TriggerNotFound)
    async def no_trigger(_: Request, exc: TriggerNotFound) -> JSONResponse:
        return error(404, "not_found", str(exc))

    @app.exception_handler(TriggerRefused)
    async def bad_trigger(_: Request, exc: TriggerRefused) -> JSONResponse:
        return error(422, "invalid_input", str(exc))

    def triggers_of(request: Request) -> Any:
        found = request.app.state.triggers
        if found is None:
            raise GatewayError(503, "unavailable", "triggers aren't set up on this gateway")
        return found

    @app.get("/v1/triggers")
    async def list_triggers(
        request: Request, me: Me, agent_id: str | None = None
    ) -> dict[str, Any]:
        """Yours; or, for those who manage triggers, all of the tenant's."""
        return {"triggers": await triggers_of(request).list(me, agent_id)}

    @app.get("/v1/agents/{agent_id}/triggers/{name}")
    async def get_trigger(agent_id: str, name: str, request: Request, me: Me) -> dict[str, Any]:
        return await triggers_of(request).get(me, agent_id, name)

    @app.post("/v1/agents/{agent_id}/triggers/{name}/enable")
    async def enable_trigger(agent_id: str, name: str, request: Request, me: Me) -> dict[str, Any]:
        """Turn it on, as you: its runs run as you, with the roles you hold now."""
        return await triggers_of(request).turn_on(me, agent_id, name)

    @app.post("/v1/agents/{agent_id}/triggers/{name}/pause")
    async def pause_trigger(agent_id: str, name: str, request: Request, me: Me) -> dict[str, Any]:
        return await triggers_of(request).pause(me, agent_id, name)

    @app.post("/v1/agents/{agent_id}/triggers/{name}/resume")
    async def resume_trigger(agent_id: str, name: str, request: Request, me: Me) -> dict[str, Any]:
        return await triggers_of(request).resume(me, agent_id, name)

    @app.post("/v1/agents/{agent_id}/triggers/{name}/fire", status_code=202)
    async def fire_trigger(agent_id: str, name: str, request: Request, me: Me) -> dict[str, Any]:
        """Fire it now, once, through the same path as its schedule."""
        return await triggers_of(request).fire(me, agent_id, name)

    @app.delete("/v1/agents/{agent_id}/triggers/{name}", status_code=204)
    async def delete_trigger(agent_id: str, name: str, request: Request, me: Me) -> Response:
        await triggers_of(request).delete(me, agent_id, name)
        return Response(status_code=204)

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

    from agent_engine.errors import (
        ConnectionRequired,
        ExecutionNotFound,
        InputNotValid,
        SignalRejected,
        SpecNotValid,
        WorkerUnavailable,
    )
    from platform_db.limits import RateLimited

    from .runs import BudgetExceeded, NotFinished, Started

    @app.exception_handler(RateLimited)
    async def too_many(_: Request, exc: RateLimited) -> JSONResponse:
        response = error(429, "rate_limited", str(exc), retryable=True)
        response.headers["Retry-After"] = str(max(1, round(exc.retry_after)))
        return response

    @app.exception_handler(InputNotValid)
    async def bad_input(_: Request, exc: InputNotValid) -> JSONResponse:
        return error(422, "invalid_input", str(exc))

    @app.exception_handler(ConnectionRequired)
    async def needs_connection(_: Request, exc: ConnectionRequired) -> JSONResponse:
        return error(422, "connection_required", str(exc))

    @app.exception_handler(ExecutionNotFound)
    async def no_run(_: Request, exc: ExecutionNotFound) -> JSONResponse:
        return error(404, "execution_not_found", "no such run")

    @app.exception_handler(WorkerUnavailable)
    async def no_worker(_: Request, exc: WorkerUnavailable) -> JSONResponse:
        response = error(503, "unavailable", str(exc), retryable=True)
        response.headers["Retry-After"] = "5"
        return response

    @app.exception_handler(SignalRejected)
    async def rejected(_: Request, exc: SignalRejected) -> JSONResponse:
        return error(422, "invalid_input", str(exc))

    @app.exception_handler(BudgetExceeded)
    async def no_credit(_: Request, exc: BudgetExceeded) -> JSONResponse:
        return error(402, "budget_exceeded", str(exc))

    @app.exception_handler(SpecNotValid)
    async def unusable(_: Request, exc: SpecNotValid) -> JSONResponse:
        # A published version that no longer verifies (its package, its catalog): the
        # platform's fault, not the caller's. The detail goes to the log only.
        log.error("a published agent couldn't start: %s", exc)
        return error(500, "internal_error", "this agent can't run right now", retryable=True)

    @app.exception_handler(Started)
    async def started(_: Request, exc: Started) -> JSONResponse:
        return JSONResponse(exc.view, status_code=202, headers={"Location": exc.view["status_url"]})

    @app.exception_handler(NotFinished)
    async def unfinished(_: Request, exc: NotFinished) -> JSONResponse:
        return JSONResponse(exc.view, status_code=202)

    def runs_of(request: Request) -> Any:
        return request.app.state.runs

    @app.post("/v1/agents/{agent_id}/runs", status_code=201)
    async def create_run(
        agent_id: str,
        body: RunRequest,
        request: Request,
        me: Me,
        version: str | None = None,
    ) -> dict[str, Any]:
        key = request.headers.get("Idempotency-Key")
        if key is not None and not 0 < len(key) <= 200:
            raise GatewayError(422, "invalid_input", "Idempotency-Key must be 1-200 characters")
        return await runs_of(request).create(
            me, agent_id, body.input, version=version, idempotency_key=key
        )

    @app.get("/v1/runs")
    async def list_runs(
        request: Request,
        me: Me,
        agent_id: str | None = None,
        status: str | None = None,
        limit: int = 50,
        cursor: str | None = None,
    ) -> dict[str, Any]:
        if not 1 <= limit <= 100:
            raise GatewayError(422, "invalid_input", "limit must be between 1 and 100")
        try:
            return await runs_of(request).list(
                me, agent_id=agent_id, status=status, limit=limit, cursor=cursor
            )
        except ValueError as exc:  # a bad cursor
            raise GatewayError(422, "invalid_input", str(exc)) from None

    @app.get("/v1/runs/{run_id}")
    async def get_run(run_id: str, request: Request, me: Me) -> dict[str, Any]:
        return await runs_of(request).get(me, run_id)

    @app.get("/v1/runs/{run_id}/result")
    async def get_result(run_id: str, request: Request, me: Me) -> dict[str, Any]:
        return await runs_of(request).result(me, run_id)

    @app.post("/v1/runs/{run_id}/cancel")
    async def cancel_run(run_id: str, request: Request, me: Me) -> dict[str, Any]:
        return await runs_of(request).cancel(me, run_id)

    @app.get("/v1/approvals")
    async def approvals(request: Request, me: Me) -> dict[str, Any]:
        """(owner, operator) The approvals waiting on your approver roles."""
        return {"approvals": await runs_of(request).approvals(me)}

    @app.post("/v1/runs/{run_id}/approvals/{instance}")
    async def decide(
        run_id: str, instance: str, body: ApprovalRequest, request: Request, me: Me
    ) -> dict[str, Any]:
        return await runs_of(request).approve(
            me,
            run_id,
            instance,
            decision=body.decision,
            payload_hash=body.payload_hash,
            role=body.role,
        )

    @app.post("/v1/runs/{run_id}/signals/{instance}")
    async def deliver(
        run_id: str, instance: str, body: SignalBody, request: Request, me: Me
    ) -> dict[str, Any]:
        return await runs_of(request).signal(
            me, run_id, instance, signal=body.signal, payload=body.payload
        )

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
