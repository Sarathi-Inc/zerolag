"""The guard in front of an AI employee's MCP and A2A surfaces (`/employees/<slug>/…`).

An ASGI app around the protocol's own app; default-deny: lifespan passes through, a websocket
is closed without reaching the inner app, any other scope type is refused. Before that app runs it does what the REST routes'
`_caller` does, with the same pieces: the slug, the bearer key (`keys.authenticate`), the
per-minute limit (one count shared with REST), then the body (at most 1 MB, within REST's
slow-body time), read only once the key is known. Refusals are REST's: `{"detail": sentence}`
with its status. The body is replayed to the inner app once, with the caller in `CALLER` for
the inner call only, and in `scope["state"]["outside_caller"]` (for work the context variable
doesn't reach). Every answer, the inner app's streamed ones included, gets the security
and no-store headers.

With `require_key=False` (the public agent card) it only checks the employee exists with
outside access on: GET only, no key, no body, no rate limit.
"""

from collections.abc import Awaitable, Callable, MutableMapping
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from starlette.requests import Request

from zerolag.employees.models import Employee
from zerolag.outside import routes
from zerolag.outside.keys import NOT_FOUND, OutsideRefused
from zerolag.outside.models import EmployeeKey
from zerolag.runtime.proxy import SLUG

Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
ASGIApp = Callable[[MutableMapping[str, Any], Receive, Send], Awaitable[None]]

ONLY_GET = "Only GET is allowed here."
WS_POLICY = 1008  # websocket close code: policy violation


@dataclass(frozen=True)
class Caller:
    employee: Employee
    key: EmployeeKey
    slug: str


CALLER: ContextVar[Caller] = ContextVar("outside_caller")
STATE_KEY = "outside_caller"  # scope["state"][STATE_KEY] holds the same Caller


def caller() -> Caller:
    """The key calling right now. Raises LookupError outside a guarded call."""
    return CALLER.get()


def caller_from_scope(scope: MutableMapping[str, Any]) -> Caller:
    """The key of a guarded request, read from its scope: for code that runs where the
    context variable doesn't reach (a task started outside the request). Raises LookupError."""
    found = (scope.get("state") or {}).get(STATE_KEY)
    if found is None:
        raise LookupError(STATE_KEY)
    return found


def _slug(scope: MutableMapping[str, Any]) -> str:
    slug = (scope.get("path_params") or {}).get("slug")
    if isinstance(slug, str):
        return slug
    parts = scope.get("path", "").split("/")
    return parts[2] if len(parts) > 2 and parts[1] == "employees" else ""


def _with_headers(send: Send) -> Send:
    """Sets the security and no-store headers on the answer's start, replacing any the inner
    app gave; the body passes through as it comes (streams stay streams)."""
    ours = [(name.encode(), value.encode()) for name, value in routes._headers().items()]
    names = {name for name, _ in ours}

    async def wrapped(message: Message) -> None:
        if message["type"] == "http.response.start":
            kept = [(n, v) for n, v in message.get("headers", []) if n.lower() not in names]
            message = {**message, "headers": [*kept, *ours]}
        await send(message)

    return wrapped


def _replay(body: bytes, receive: Receive) -> Receive:
    """The body read by the guard, once, then whatever comes next (a disconnect)."""
    sent = False

    async def replay() -> Message:
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}
        return await receive()

    return replay


class KeyGuard:
    def __init__(self, inner: ASGIApp, *, require_key: bool = True) -> None:
        self.inner = inner
        self.require_key = require_key

    async def __call__(self, scope: MutableMapping[str, Any], receive: Receive, send: Send):
        kind = scope["type"]
        if kind == "lifespan":
            await self.inner(scope, receive, send)
            return
        if kind == "websocket":  # never reaches the inner app
            await send({"type": "websocket.close", "code": WS_POLICY})
            return
        if kind != "http":
            raise RuntimeError(f"KeyGuard refuses {kind!r} scopes.")
        send = _with_headers(send)
        slug = _slug(scope)
        request = Request(scope, receive)
        if not self.require_key:
            await self._card(scope, receive, send, request, slug)
            return
        try:
            employee, key = await routes._caller(request, slug)
            body = await routes._raw_body(request)
        except OutsideRefused as exc:
            await routes._refused(exc)(scope, receive, send)
            return
        who = Caller(employee=employee, key=key, slug=slug)
        state = scope.get("state")
        if state is None:
            state = scope["state"] = {}
        state[STATE_KEY] = who
        token = CALLER.set(who)
        try:
            await self.inner(scope, _replay(body, receive), send)
        finally:
            CALLER.reset(token)

    async def _card(self, scope, receive: Receive, send: Send, request: Request, slug: str):
        if request.method not in ("GET", "HEAD"):
            answer = routes._error(405, ONLY_GET)
            answer.headers["allow"] = "GET, HEAD"
            await answer(scope, receive, send)
            return
        on = None
        if SLUG.fullmatch(slug):
            async with request.app.state.sessionmaker() as db:
                on = await db.scalar(select(Employee.outside_enabled).where(Employee.slug == slug))
        if not on:
            await routes._error(404, NOT_FOUND)(scope, receive, send)
            return
        await self.inner(scope, receive, send)
