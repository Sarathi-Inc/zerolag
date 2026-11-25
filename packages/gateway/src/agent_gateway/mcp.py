"""The MCP adapter (ADR 0015, #187): the tenant's published agents as MCP tools.

`POST /mcp` speaks MCP 2026-07-28, statelessly: every request carries its own
credential and protocol version, so any gateway instance can answer it. The adapter
signs the caller in exactly as REST does (the same tokens, keys and rate limits), but
an OIDC token must be meant for this endpoint (its own audience), so a token issued to
the builder UI can't be replayed here, nor an MCP client's on REST.

It holds no agent logic: its tools call the gateway's registry and runs, as REST does.
"""

from __future__ import annotations

import contextvars
import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import mcp_types as types
from mcp.server.caching import CacheHint
from mcp.server.lowlevel.server import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp_types import UNSUPPORTED_PROTOCOL_VERSION, UnsupportedProtocolVersionErrorData
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.types import Receive, Scope, Send

from .identity import Authenticator, Identity, NotAuthenticated, NotAuthorized
from .mcp_tools import RUN_TOOLS, agent_tool

log = logging.getLogger(__name__)

PROTOCOL = "2026-07-28"  # the only version served (ADR 0015 §1)
PATH = "/mcp"
METADATA_PATH = "/.well-known/oauth-protected-resource"

# The caller of the request being served. Set by the adapter before the SDK dispatches
# it, in the same task (stateless JSON mode), so a handler can't see anyone else's.
CALLER: contextvars.ContextVar[Identity] = contextvars.ContextVar("mcp_caller")


def caller() -> Identity:
    """Who this request is from. Only the adapter sets it, from the credential."""
    return CALLER.get()


class McpAdapter:
    """The ASGI app behind `/mcp`. Start it with `run()` (the gateway's lifespan does)."""

    def __init__(
        self,
        authenticator: Authenticator,
        *,
        resource_url: str,
        authorization_servers: tuple[str, ...] = (),
        callers: Any = None,  # platform_db.callers.CallerLimits: the same buckets as REST
        registry: Any = None,  # registry.Registry: what the caller may run
        runs: Any = None,  # runs.Runs: the canonical execution API
        conversations: Any = None,  # conversations.Conversations: chat agents (ADR 0020 §5)
        sync_seconds: float = 20.0,  # how long a call waits for its run (MCP_SYNC_SECONDS)
        allowed_hosts: tuple[str, ...] = (),  # more Host values to accept (MCP_ALLOWED_HOSTS)
        allowed_origins: tuple[str, ...] = (),  # browser origins to accept (MCP_ALLOWED_ORIGINS)
        server: Server[Any] | None = None,
    ) -> None:
        self.authenticator = authenticator
        self.resource_url = resource_url.rstrip("/")
        self.authorization_servers = authorization_servers
        self.callers = callers
        self.registry = registry
        self.runs = runs
        self.conversations = conversations
        self.sync_seconds = sync_seconds
        self.allowed_hosts, self.allowed_origins = _rebinding_rules(
            self.resource_url, allowed_hosts, allowed_origins
        )
        if server is None:
            server = Server(
                "agent-builder",
                version="1",
                title="Agent Builder",
                # A new agent shows within a minute; one caller's list is never another's.
                cache_hints={"tools/list": CacheHint(ttl_ms=60_000, scope="private")},
                on_list_tools=self._list_tools,
                on_call_tool=self._call_tool,
            )
            self._serve_tasks(server)
        self.server = server
        self.manager: StreamableHTTPSessionManager | None = None

    @asynccontextmanager
    async def run(self) -> AsyncIterator[None]:
        # A manager runs once: a new one for each run (each app startup, each test).
        self.manager = StreamableHTTPSessionManager(
            app=self.server, stateless=True, json_response=True
        )
        async with self.manager.run():
            yield
        self.manager = None

    # --- discovery (#188) ----------------------------------------------------------------

    async def tools(self, identity: Identity) -> list[types.Tool]:
        """The caller's agents in ID order, then the run tools. Nothing for a caller who
        may not run agents."""
        try:
            agents = await self.registry.runnable(identity)
        except NotAuthorized:
            return []
        return [agent_tool(a.agent_id, a.spec) for a in agents] + list(RUN_TOOLS)

    async def _list_tools(self, ctx: Any, params: Any) -> types.ListToolsResult:
        return types.ListToolsResult(tools=await self.tools(caller()))

    # --- calls (#189) --------------------------------------------------------------------

    async def _call_tool(self, ctx: Any, params: types.CallToolRequestParams) -> Any:
        from .mcp_calls import call_agent
        from .mcp_runs import call_run_tool, created, unfinished, wants_tasks

        identity = caller()
        if params.name in {t.name for t in RUN_TOOLS}:
            return await call_run_tool(
                self.runs, identity, params.name, params.arguments, wait=self.sync_seconds
            )
        meta = params.meta if isinstance(params.meta, dict) else None
        result = await call_agent(
            self.runs, identity, params.name, params.arguments, meta, wait=self.sync_seconds,
            conversations=self.conversations,
        )  # fmt: skip
        if wants_tasks(meta) and unfinished(result):
            return created(result)  # the client follows it with tasks/get (#190)
        return result

    # --- the Tasks extension (#190) ----------------------------------------------------

    def _serve_tasks(self, server: Server[Any]) -> None:
        from .mcp_runs import TASKS, TaskParams, cancel_task, declared, get_task, update_task

        async def get(ctx: Any, params: TaskParams) -> dict[str, Any]:
            declared(params)
            return await get_task(self.runs, caller(), params.task_id)

        async def cancel(ctx: Any, params: TaskParams) -> dict[str, Any]:
            declared(params)
            return await cancel_task(self.runs, caller(), params.task_id)

        async def update(ctx: Any, params: TaskParams) -> dict[str, Any]:
            declared(params)
            await get_task(self.runs, caller(), params.task_id)  # only the caller's tasks
            return update_task()

        server.add_request_handler("tasks/get", TaskParams, get)
        server.add_request_handler("tasks/cancel", TaskParams, cancel)
        server.add_request_handler("tasks/update", TaskParams, update)
        server.extensions[TASKS] = {}  # advertised by server/discover

    # --- the protected-resource metadata (RFC 9728) -------------------------------------

    @property
    def metadata_url(self) -> str:
        """Where a client finds who issues tokens for this endpoint: the well-known path
        goes between the host and the resource's path (RFC 9728 §3.1)."""
        scheme, _, rest = self.resource_url.partition("://")
        host, slash, path = rest.partition("/")
        return f"{scheme}://{host}{METADATA_PATH}{slash}{path}"

    def metadata(self) -> dict[str, Any]:
        return {
            "resource": self.resource_url,
            "authorization_servers": list(self.authorization_servers),
            "bearer_methods_supported": ["header"],
            "resource_name": "Agent Builder",
        }

    # --- serving ------------------------------------------------------------------------

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        request = Request(scope)
        # The body is read first, capped, so a refusal can name the request it refuses
        # (2026-07-28: an error answers with the request's id), then replayed to the SDK.
        body = await _read_body(receive, MAX_BODY)
        if body is None:
            response: Response | None = JSONResponse(
                _rpc_error(None, -32600, f"the request is over {MAX_BODY} bytes"),
                status_code=413,
            )
        else:
            response = await self._refusal(request, _request_id(body))
        if response is not None:
            await response(scope, receive, send)
            return
        receive = _replay(body, receive)
        identity = request.state.identity
        from agent_telemetry import annotate_request

        # What was asked, from the headers 2026-07-28 requires (no body parsing): the
        # gateway's request span, and so Jaeger, can be searched by them (#191).
        annotate_request(
            mcp__method=request.headers.get("Mcp-Method"),
            mcp__name=request.headers.get("Mcp-Name"),
            mcp__protocol__version=PROTOCOL,
        )
        token = CALLER.set(identity)
        try:
            if self.manager is None:
                raise RuntimeError("the MCP adapter isn't running: enter McpAdapter.run()")
            await self.manager.handle_request(scope, receive, send)
        finally:
            CALLER.reset(token)

    async def _refusal(self, request: Request, request_id: Any = None) -> Response | None:
        """Why this request isn't served, or None. Sets the caller's identity on the
        request's state, which the gateway's audit and traces read."""
        # DNS rebinding (MCP: servers MUST validate Origin): a page in someone's browser
        # that renamed itself to this address is refused before anything else (#192).
        host, origin = request.headers.get("host", ""), request.headers.get("origin")
        if not _matches(host, self.allowed_hosts):
            return JSONResponse(
                _rpc_error(request_id, -32600, "this Host isn't served here"), status_code=421
            )
        if origin is not None and not _matches(origin, self.allowed_origins):
            return JSONResponse(
                _rpc_error(request_id, -32600, "this Origin isn't allowed"), status_code=403
            )
        if request.method != "POST":
            # 2026-07-28 has no GET stream and no sessions to DELETE.
            return JSONResponse(
                _rpc_error(request_id, -32600, "MCP requests are POSTs to this URL"),
                status_code=405,
                headers={"Allow": "POST"},
            )
        version = request.headers.get("MCP-Protocol-Version")
        if version != PROTOCOL:
            data = UnsupportedProtocolVersionErrorData(
                supported=[PROTOCOL], requested=version or ""
            )
            return JSONResponse(
                _rpc_error(
                    request_id,
                    UNSUPPORTED_PROTOCOL_VERSION,
                    f"this server speaks MCP {PROTOCOL} only",
                    data.model_dump(mode="json"),
                ),
                status_code=400,
            )
        header = request.headers.get("Authorization")
        try:
            identity = await self.authenticator.authenticate(header)
        except NotAuthenticated as exc:
            return self._unauthenticated(str(exc), sent=bool(header), request_id=request_id)
        request.state.identity = identity
        if self.callers is not None:
            from platform_db.limits import RateLimited

            try:  # the caller's own bucket, shared with REST
                await self.callers.take(identity.tenant_id, _caller_key(identity))
            except RateLimited as exc:
                return JSONResponse(
                    _rpc_error(request_id, -32000, f"rate limited: {exc}"),
                    status_code=429,
                    headers={"Retry-After": str(max(1, round(exc.retry_after)))},
                )
        return None

    def _unauthenticated(self, message: str, *, sent: bool, request_id: Any = None) -> Response:
        challenge = f'Bearer resource_metadata="{self.metadata_url}"'
        if sent:  # RFC 6750 §3.1: a credential was sent and wasn't accepted
            challenge += ', error="invalid_token"'
        return JSONResponse(
            _rpc_error(request_id, -32001, message),
            status_code=401,
            headers={"WWW-Authenticate": challenge},
        )


LOOPBACK = ("127.0.0.1", "localhost", "[::1]")


def _rebinding_rules(
    resource_url: str, hosts: tuple[str, ...], origins: tuple[str, ...]
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """The Host and Origin values served: the resource's own, any port on loopback when
    it's served on loopback, and what the operator adds. `*` matches any port."""
    scheme, _, rest = resource_url.partition("://")
    authority = rest.partition("/")[0]
    name = authority.rsplit(":", 1)[0] if not authority.endswith("]") else authority
    allowed_hosts, allowed_origins = [authority], [f"{scheme}://{authority}"]
    if name in LOOPBACK:
        allowed_hosts += [f"{h}:*" for h in LOOPBACK] + list(LOOPBACK)
        allowed_origins += [f"http://{h}:*" for h in LOOPBACK]
    return tuple(allowed_hosts) + hosts, tuple(allowed_origins) + origins


def _matches(value: str, allowed: tuple[str, ...]) -> bool:
    value = value.strip().lower()
    for rule in allowed:
        rule = rule.lower()
        if rule.endswith(":*"):
            base, _, port = value.rpartition(":")
            if base == rule[:-2] and port.isdigit():
                return True
        elif value == rule:
            return True
    return False


MAX_BODY = 4 * 1024 * 1024  # the SDK's own limit (DEFAULT_MAX_REQUEST_BODY_SIZE)


async def _read_body(receive: Receive, limit: int) -> bytes | None:
    """The request's body, or None if it's over the limit: read before anyone is signed
    in, so it's capped."""
    chunks, size = [], 0
    while True:
        message = await receive()
        if message["type"] != "http.request":
            break
        chunk = message.get("body", b"")
        size += len(chunk)
        if size > limit:
            return None
        chunks.append(chunk)
        if not message.get("more_body"):
            break
    return b"".join(chunks)


def _request_id(body: bytes) -> Any:
    """The JSON-RPC id, if the body is a request with one; else None (JSON-RPC's own
    answer for a request whose id can't be read)."""
    try:
        message = json.loads(body)
    except ValueError:
        return None
    value = message.get("id") if isinstance(message, dict) else None
    return value if isinstance(value, str | int) and not isinstance(value, bool) else None


def _replay(body: bytes, receive: Receive) -> Receive:
    """A receive that gives the SDK the body already read, then the connection's own."""
    pending = True

    async def replayed() -> dict[str, Any]:
        nonlocal pending
        if pending:
            pending = False
            return {"type": "http.request", "body": body, "more_body": False}
        return await receive()

    return replayed  # type: ignore[return-value]


def _caller_key(identity: Identity) -> str:
    from .app import caller_of

    return caller_of(identity)


def _rpc_error(request_id: Any, code: int, message: str, data: Any = None) -> dict[str, Any]:
    error: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    return {"jsonrpc": "2.0", "id": request_id, "error": error}


def install(app: Any, adapter: McpAdapter) -> None:
    """Serve `/mcp` and its metadata on the gateway's app."""
    from starlette.routing import Route

    app.state.mcp = adapter
    if adapter.registry is None:
        adapter.registry = app.state.registry
    if adapter.runs is None:
        adapter.runs = app.state.runs
    app.router.routes.append(Route(PATH, endpoint=adapter, include_in_schema=False))
    suffix = adapter.resource_url.partition("://")[2].partition("/")[2]

    async def metadata(_: Request) -> JSONResponse:
        return JSONResponse(adapter.metadata())

    paths = {METADATA_PATH, f"{METADATA_PATH}/{suffix}" if suffix else METADATA_PATH}
    for path in sorted(paths):
        app.router.routes.append(Route(path, endpoint=metadata, methods=["GET"]))


__all__ = ["PROTOCOL", "McpAdapter", "caller", "install"]
