"""The A2A adapter (ADR 0016, #205): each published agent as an A2A 1.0 agent.

    GET  /.well-known/agent-card.json                    the platform's public card
    GET  /a2a/agents/{agent_id}/.well-known/agent-card.json   an agent's card
    POST /a2a/agents/{agent_id}                          its JSON-RPC endpoint

One A2A agent per published agent (ADR 0016 §1): its card is its published spec, and
it's served only to a caller who may run it, so a tenant's agents aren't public. The
caller signs in as on REST, with a token for this endpoint's own audience or an API
key, and the tenant comes from the credential, never from a request.

The protocol is the SDK's (`a2a-sdk`: JSON-RPC, validation, versions, SSE); what each
operation does is ours (`A2AHandler`), over the gateway's runs and registry. The
SDK's own task store is never used: a task is a run. No agent logic lives here.
"""

from __future__ import annotations

import contextvars
import re
from dataclasses import dataclass
from typing import Any

from a2a.server.request_handlers.request_handler import RequestHandler
from a2a.server.request_handlers.response_helpers import agent_card_to_dict
from a2a.server.routes.jsonrpc_dispatcher import JsonRpcDispatcher
from a2a.types import (
    AgentCapabilities,
    AgentCard,
    AgentExtension,
    AgentInterface,
    AgentSkill,
    HTTPAuthSecurityScheme,
    OpenIdConnectSecurityScheme,
    SecurityRequirement,
    SecurityScheme,
    StringList,
)
from a2a.utils.errors import (
    InvalidParamsError,
    PushNotificationNotSupportedError,
    TaskNotFoundError,
    UnsupportedOperationError,
)
from google.protobuf import struct_pb2
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.types import Receive, Scope, Send

from .identity import Authenticator, Identity, NotAuthenticated, NotAuthorized
from .mcp_tools import describe

PREFIX = "/a2a/agents/"
CARD_PATH = "/.well-known/agent-card.json"
PROTOCOL = "1.0"
INPUT_SCHEMA_EXTENSION = "io.sarathi/input-schema"  # the contract's input (ADR 0016 §2)
_AGENT = re.compile(r"^/a2a(?:/agents/(?P<agent>[a-z][a-z0-9_-]{2,62}))?(?P<rest>/.*)?$")


@dataclass(frozen=True)
class Call:
    """Who's calling, and which agent: set by the adapter, from the credential and the
    path, before the SDK dispatches. A handler reads nothing else to decide either."""

    identity: Identity
    agent_id: str | None  # None: the platform's own endpoint, which runs nothing


CALL: contextvars.ContextVar[Call] = contextvars.ContextVar("a2a_call")


def call() -> Call:
    return CALL.get()


class A2AAdapter:
    """The ASGI app behind `/a2a/agents/...`."""

    def __init__(
        self,
        authenticator: Authenticator,
        *,
        base_url: str,  # the gateway's public URL, e.g. http://127.0.0.1:8480
        issuer: str | None = None,  # the OIDC issuer, for the cards' security schemes
        callers: Any = None,  # platform_db.callers.CallerLimits: the same buckets as REST
        registry: Any = None,
        runs: Any = None,
        sync_seconds: float = 20.0,  # how long SendMessage waits (A2A_SYNC_SECONDS)
        conversations: Any = None,  # conversations.Conversations: chat agents (ADR 0020 §5)
        pushes: Any = None,  # a2a_push.PushConfigs: push notifications (#214)
    ) -> None:
        self.authenticator = authenticator
        self.base_url = base_url.rstrip("/")
        self.issuer = issuer
        self.callers = callers
        self.registry = registry
        self.runs = runs
        self.conversations = conversations
        self.pushes = pushes
        self.sync_seconds = sync_seconds
        self.dispatcher = JsonRpcDispatcher(request_handler=A2AHandler(self))

    # --- serving -----------------------------------------------------------------------

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        request = Request(scope, receive)
        found = _AGENT.match(request.url.path)
        if found is None:
            await JSONResponse({"error": "not found"}, status_code=404)(scope, receive, send)
            return
        agent_id, rest = found["agent"], found["rest"] or ""
        # Spans are named by template, never by ID (#38): the gateway's middleware reads
        # the route's path; this mount has none of its own, so it says which it is.
        scope["route"] = _Template(
            "/a2a"
            if agent_id is None
            else f"{PREFIX}{{agent_id}}" + (CARD_PATH if rest == CARD_PATH else "")
        )
        if agent_id is None and rest not in ("", "/"):
            await JSONResponse({"error": "not found"}, status_code=404)(scope, receive, send)
            return
        identity, refusal = await self._sign_in(request)
        if refusal is not None:
            await refusal(scope, receive, send)
            return
        from agent_telemetry import annotate_request

        if agent_id is not None and rest == CARD_PATH and request.method == "GET":
            annotate_request(a2a__method="GetAgentCard", agent__id=agent_id)  # (#208)
            response = await self._card(identity, agent_id)  # type: ignore[arg-type]
            await response(scope, receive, send)
            return
        if rest not in ("", "/") or request.method != "POST":
            await JSONResponse({"error": "not found"}, status_code=404)(scope, receive, send)
            return
        if agent_id is not None and await self.runnable(identity, agent_id) is None:  # type: ignore[arg-type]
            # As for its card: nobody learns that an agent they can't run exists.
            await JSONResponse({"error": "not found"}, status_code=404)(scope, receive, send)
            return
        # The request's span says what was asked, for Jaeger (#208). The body is read
        # once: the dispatcher gets the same request, whose body Starlette keeps.
        annotate_request(
            a2a__method=await _method(request),
            agent__id=agent_id,
            a2a__version=request.headers.get("A2A-Version") or None,
        )
        token = CALL.set(Call(identity, agent_id))  # type: ignore[arg-type]
        try:
            response = await self.dispatcher.handle_requests(request)
            await response(scope, receive, send)
        finally:
            CALL.reset(token)

    async def _sign_in(self, request: Request) -> tuple[Identity | None, Response | None]:
        header = request.headers.get("Authorization")
        try:
            identity = await self.authenticator.authenticate(header)
        except NotAuthenticated as exc:
            challenge = 'Bearer realm="agent-builder"'
            if header:
                challenge += ', error="invalid_token"'
            return None, JSONResponse(
                {"error": {"code": "not_authenticated", "message": str(exc)}},
                status_code=401,
                headers={"WWW-Authenticate": challenge},
            )
        request.state.identity = identity  # the gateway's audit and traces read it
        if self.callers is not None:
            from platform_db.limits import RateLimited

            from .app import caller_of

            try:  # the caller's own bucket, shared with REST and MCP
                await self.callers.take(identity.tenant_id, caller_of(identity))
            except RateLimited as exc:
                return None, JSONResponse(
                    {"error": {"code": "rate_limited", "message": str(exc)}},
                    status_code=429,
                    headers={"Retry-After": str(max(1, round(exc.retry_after)))},
                )
        return identity, None

    async def _card(self, identity: Identity, agent_id: str) -> Response:
        """An agent's card, for a caller who may run it. Anyone else, another tenant's
        caller included, finds no agent: not whether it exists."""
        agent = await self.runnable(identity, agent_id)
        if agent is None:
            return JSONResponse({"error": "not found"}, status_code=404)
        return _card_response(
            self.agent_card(agent.agent_id, agent.spec), last_modified=agent.published_at
        )

    async def runnable(self, identity: Identity, agent_id: str) -> Any:
        """The version of this agent a new run gets, if the caller may run it."""
        try:
            agents = await self.registry.runnable(identity)
        except NotAuthorized:
            return None
        return next((a for a in agents if a.agent_id == agent_id), None)

    # --- cards -------------------------------------------------------------------------

    def agent_url(self, agent_id: str) -> str:
        return f"{self.base_url}{PREFIX}{agent_id}"

    def security(self) -> tuple[dict[str, SecurityScheme], list[SecurityRequirement]]:
        schemes = {
            "bearer": SecurityScheme(
                http_auth_security_scheme=HTTPAuthSecurityScheme(
                    scheme="Bearer",
                    description="An API key (abk_...), or an access token for this endpoint",
                )
            )
        }
        if self.issuer:
            schemes["oidc"] = SecurityScheme(
                open_id_connect_security_scheme=OpenIdConnectSecurityScheme(
                    open_id_connect_url=f"{self.issuer}/.well-known/openid-configuration",
                    description="Sign in; the token must be for agent-builder-a2a",
                )
            )
        # Either scheme will do: one requirement each.
        requirements = [SecurityRequirement(schemes={name: StringList()}) for name in schemes]
        return schemes, requirements

    def agent_card(self, agent_id: str, spec: dict[str, Any]) -> AgentCard:
        """An agent's card, from its published spec only (ADR 0016 §2)."""
        metadata = spec.get("metadata") or {}
        contract = spec.get("contract") or {}
        input_schema = contract.get("input") or {"type": "object"}
        modes = ["application/json"] + (["text/plain"] if text_field(input_schema) else [])
        schemes, requirements = self.security()
        params = struct_pb2.Struct()
        params.update({"schema": input_schema})
        return AgentCard(
            name=metadata.get("name") or agent_id,
            description=(metadata.get("description") or metadata.get("name") or agent_id).strip(),
            version=str(spec.get("version") or ""),
            supported_interfaces=[
                AgentInterface(
                    url=self.agent_url(agent_id),
                    protocol_binding="JSONRPC",
                    protocol_version=PROTOCOL,
                )
            ],
            capabilities=AgentCapabilities(
                streaming=True,
                push_notifications=self.pushes is not None,  # #214
                extended_agent_card=False,
                extensions=[
                    AgentExtension(
                        uri=INPUT_SCHEMA_EXTENSION,
                        description="The JSON Schema a message's data part must match",
                        required=False,
                        params=params,
                    )
                ],
            ),
            security_schemes=schemes,
            security_requirements=requirements,
            default_input_modes=modes,
            default_output_modes=["application/json"],
            skills=[
                AgentSkill(
                    id=agent_id,
                    name=metadata.get("name") or agent_id,
                    description=describe(spec),
                    tags=list(metadata.get("tags") or []) or [agent_id],
                    input_modes=modes,
                    output_modes=["application/json"],
                )
            ],
        )

    def platform_card(self) -> AgentCard:
        """The domain's public card: how to sign in, and where agents are. It names no
        tenant's agent: each is at /a2a/agents/{id}, for those who may run it."""
        schemes, requirements = self.security()
        return AgentCard(
            name="Agent Builder",
            description=(
                "A platform of published agents. Each agent is an A2A agent of its own, "
                f"at {self.base_url}{PREFIX}{{agent_id}}, whose card is at "
                f"{self.base_url}{PREFIX}{{agent_id}}{CARD_PATH}, for callers who may run "
                "it. An admin of the agent's tenant gives you its ID and a credential."
            ),
            version="1",
            supported_interfaces=[
                AgentInterface(
                    url=f"{self.base_url}/a2a",
                    protocol_binding="JSONRPC",
                    protocol_version=PROTOCOL,
                )
            ],
            capabilities=AgentCapabilities(streaming=False, push_notifications=False),
            security_schemes=schemes,
            security_requirements=requirements,
            default_input_modes=["application/json"],
            default_output_modes=["application/json"],
            # A card needs a skill (A2A §4.4.1): this one says where the agents are.
            skills=[
                AgentSkill(
                    id="find-agents",
                    name="Where this platform's agents are",
                    description=(
                        f"Nothing runs here. Each agent is at {self.base_url}{PREFIX}"
                        "{agent_id}, with its own card, for callers who may run it."
                    ),
                    tags=["directory"],
                )
            ],
        )


async def _method(request: Request) -> str | None:
    """The JSON-RPC method, if the body names a known one (a span attribute only)."""
    try:
        method = (await request.json()).get("method")
    except (ValueError, AttributeError):
        return None
    return method if method in JsonRpcDispatcher.METHOD_TO_MODEL else "unknown"


def text_field(schema: dict[str, Any]) -> str | None:
    """The one property a plain-text message fills: when the input has exactly one
    required property, a string (ADR 0016 §4)."""
    required = schema.get("required") or []
    if len(required) != 1:
        return None
    prop = (schema.get("properties") or {}).get(required[0]) or {}
    return required[0] if prop.get("type") == "string" else None


def _card_response(card: AgentCard, last_modified: Any = None) -> Response:
    import hashlib
    import json
    from email.utils import format_datetime

    body = agent_card_to_dict(card)
    etag = '"' + hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()[:32] + '"'
    headers = {"ETag": etag, "Cache-Control": "private, max-age=60"}
    if last_modified is not None:  # when the version it describes was published (#209)
        headers["Last-Modified"] = format_datetime(last_modified, usegmt=True)
    return JSONResponse(body, headers=headers)


class A2AHandler(RequestHandler):
    """What each A2A operation does (ADR 0016 §4-7): over the gateway's runs, as REST.
    Streaming and the rest come with #207."""

    def __init__(self, adapter: A2AAdapter) -> None:
        self.adapter = adapter

    def _agent(self) -> tuple[Identity, str]:
        c = call()
        if c.agent_id is None:
            raise UnsupportedOperationError(
                message=f"this is the platform's card: each agent is at {PREFIX}{{agent_id}}"
            )
        return c.identity, c.agent_id

    async def on_message_send(self, params: Any, context: Any) -> Any:
        """A message starts a run; the task is the run (ADR 0016 §4)."""
        from .a2a_tasks import admit

        identity, agent_id = self._agent()
        agent = await self.adapter.runnable(identity, agent_id)
        if agent is None:  # checked before dispatch; a release could change in between
            raise TaskNotFoundError(message="no such agent")
        wait = 0.0 if params.configuration.return_immediately else self.adapter.sync_seconds
        before = None
        if params.configuration.HasField("task_push_notification_config"):
            # Kept before the run can start, so no update is missed (#214).
            pushes = self._pushes()
            config = params.configuration.task_push_notification_config
            if agent.spec.get("chat") and not params.message.context_id:
                import uuid  # the server mints the context now: the config names it too

                params.message.context_id = uuid.uuid4().hex

            async def before(run_id: str) -> None:
                await self._keep(pushes, identity, agent_id, run_id,
                                 params.message.context_id or None, config)  # fmt: skip

        return await admit(self.adapter.runs, identity, agent, params.message, wait=wait,
                           conversations=self.adapter.conversations,
                           before_admit=before)  # fmt: skip

    async def on_get_task(self, params: Any, context: Any) -> Any:
        from .a2a_tasks import task

        identity, agent_id = self._agent()
        return await task(self.adapter.runs, identity, agent_id, params.id)

    async def on_cancel_task(self, params: Any, context: Any) -> Any:
        from .a2a_tasks import cancel

        identity, agent_id = self._agent()
        return await cancel(self.adapter.runs, identity, agent_id, params.id)

    async def on_list_tasks(self, params: Any, context: Any) -> Any:
        from .a2a_tasks import listing

        identity, agent_id = self._agent()
        return await listing(self.adapter.runs, identity, agent_id, params)

    async def on_message_send_stream(self, params: Any, context: Any) -> Any:  # type: ignore[override]
        from .a2a_tasks import stream

        identity, agent_id = self._agent()
        agent = await self.adapter.runnable(identity, agent_id)
        if agent is None:
            raise TaskNotFoundError(message="no such agent")
        async for event in stream(self.adapter.runs, identity, agent, params.message,
                                  conversations=self.adapter.conversations):  # fmt: skip
            yield event

    async def on_subscribe_to_task(self, params: Any, context: Any) -> Any:  # type: ignore[override]
        from .a2a_tasks import subscribe

        identity, agent_id = self._agent()
        async for event in subscribe(self.adapter.runs, identity, agent_id, params.id):
            yield event

    # --- push notifications (ADR 0016 §6, amended in #214) -----------------------------

    def _pushes(self) -> Any:
        if self.adapter.pushes is None:
            raise PushNotificationNotSupportedError(message="push notifications aren't offered")
        return self.adapter.pushes

    async def _own_task(self, task_id: str) -> tuple[Identity, str, dict[str, Any]]:
        """The task, if the caller started it, through this agent's endpoint: a push
        config is its caller's own. Anyone else's task isn't found."""
        from .a2a_tasks import _view

        identity, agent_id = self._agent()
        view = await _view(self.adapter.runs, identity, agent_id, task_id)
        if view.get("principal_id") != identity.principal_id:
            raise TaskNotFoundError()
        return identity, agent_id, view

    @staticmethod
    async def _keep(
        pushes: Any, identity: Identity, agent_id: str, run_id: str, context_id: str | None,
        config: Any,
    ) -> dict[str, Any]:  # fmt: skip
        from .a2a_push import PushConfigRefused

        try:
            return await pushes.create(
                identity,
                run_id=run_id,
                agent_id=agent_id,
                context_id=context_id,
                config_id=config.id,
                url=config.url,
                token=config.token,
                scheme=config.authentication.scheme,
                credentials=config.authentication.credentials,
            )
        except PushConfigRefused as exc:
            raise InvalidParamsError(message=str(exc)) from None

    async def on_create_task_push_notification_config(self, params: Any, context: Any) -> Any:
        pushes = self._pushes()
        identity, agent_id, view = await self._own_task(params.task_id)
        kept = await self._keep(pushes, identity, agent_id, view["id"],
                                view.get("context_id"), params)  # fmt: skip
        return _push_config(kept)

    async def on_get_task_push_notification_config(self, params: Any, context: Any) -> Any:
        pushes = self._pushes()
        identity, _, view = await self._own_task(params.task_id)
        kept = await pushes.get(identity, view["id"], params.id)
        if kept is None:  # as the SDK's own handler answers
            raise TaskNotFoundError(message="no such push config for this task")
        return _push_config(kept)

    async def on_list_task_push_notification_configs(self, params: Any, context: Any) -> Any:
        from a2a.types import ListTaskPushNotificationConfigsResponse

        pushes = self._pushes()
        identity, _, view = await self._own_task(params.task_id)
        configs = [_push_config(c) for c in await pushes.list(identity, view["id"])]
        return ListTaskPushNotificationConfigsResponse(configs=configs)

    async def on_delete_task_push_notification_config(self, params: Any, context: Any) -> Any:
        """Idempotent: deleting it again is no error (A2A §3.1.10)."""
        pushes = self._pushes()
        identity, _, view = await self._own_task(params.task_id)
        await pushes.delete(identity, view["id"], params.id)
        return None

    async def on_get_extended_agent_card(self, *args: Any, **kwargs: Any) -> Any:
        """Cards say `extendedAgentCard: false`: an operation a card doesn't declare is
        UnsupportedOperation (A2A §3.3.4; the TCK's CORE-CAP-003, #209)."""
        self._agent()
        raise UnsupportedOperationError(message="this agent's card is all there is")


def _push_config(kept: dict[str, Any]) -> Any:
    """A config as A2A shows it: its URL and scheme, never the token or credentials."""
    from a2a.types import AuthenticationInfo, TaskPushNotificationConfig

    config = TaskPushNotificationConfig(id=kept["id"], task_id=kept["task_id"], url=kept["url"])
    if kept.get("scheme"):
        config.authentication.CopyFrom(AuthenticationInfo(scheme=kept["scheme"]))
    return config


def install(app: Any, adapter: A2AAdapter) -> None:
    """Serve the A2A routes on the gateway's app."""
    from starlette.routing import Mount, Route

    app.state.a2a = adapter
    if adapter.registry is None:
        adapter.registry = app.state.registry
    if adapter.runs is None:
        adapter.runs = app.state.runs

    async def platform(_: Request) -> Response:
        return _card_response(adapter.platform_card())

    app.router.routes.append(Route(CARD_PATH, endpoint=platform, methods=["GET"]))
    prefixed = _Prefixed(adapter)
    app.router.routes.append(Route("/a2a", endpoint=prefixed))  # the platform's own endpoint
    app.router.routes.append(Mount("/a2a", app=prefixed))


@dataclass(frozen=True)
class _Template:
    path: str


class _Prefixed:
    """A mount keeps the scope's full path in `path` (Starlette sets `root_path` and the
    rest): hand the adapter the full path, as it matches on it."""

    def __init__(self, adapter: A2AAdapter) -> None:
        self.adapter = adapter

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        await self.adapter(scope, receive, send)


__all__ = ["CALL", "A2AAdapter", "A2AHandler", "Call", "call", "install", "text_field"]
