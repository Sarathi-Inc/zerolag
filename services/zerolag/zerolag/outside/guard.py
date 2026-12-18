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

With `mode="token"` (Zerolag's own MCP server at `/mcp`) there is no slug: the bearer is a
personal token (`tokens.authenticate`, its last use committed) whose owner isn't disabled,
the minute limit counts by the token's id, and the caller is a `TokenCaller`. An employee key on
`/mcp` is refused (401). On `/employees/<slug>/…` a use token (`use`, reaching that employee) is
taken in a key's place (`keys.authenticate`): the caller is a `Caller` whose `key` is the token;
any other personal token is refused (401).
"""

from collections.abc import Awaitable, Callable, MutableMapping
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Literal

from sqlalchemy import select
from starlette.requests import Request

from zerolag.accounts.models import User
from zerolag.employees.models import Employee
from zerolag.outside import routes, tokens
from zerolag.outside.intake import RETRY_AFTER_S, TOO_FAST_TOKEN
from zerolag.outside.keys import NOT_FOUND, OutsideRefused
from zerolag.outside.models import EmployeeKey, PersonalToken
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
    key: EmployeeKey | PersonalToken  # a use token in a key's place
    slug: str


@dataclass(frozen=True)
class TokenCaller:
    token: PersonalToken
    owner_id: str


CALLER: ContextVar[Caller | TokenCaller] = ContextVar("outside_caller")
STATE_KEY = "outside_caller"  # scope["state"][STATE_KEY] holds the same caller


def caller() -> Caller:
    """The key (or use token) calling an employee's address right now. Raises LookupError
    outside a key-guarded call (a `/mcp` token's call included)."""
    found = CALLER.get()
    if isinstance(found, Caller):
        return found
    raise LookupError(STATE_KEY)


def token_caller() -> TokenCaller:
    """The personal token calling right now. Raises LookupError outside a token-guarded call."""
    found = CALLER.get()
    if isinstance(found, TokenCaller):
        return found
    raise LookupError(STATE_KEY)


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


async def _key_caller(request: Request, slug: str) -> Caller:
    employee, key = await routes._caller(request, slug)
    return Caller(employee=employee, key=key, slug=slug)


async def _token_caller(request: Request) -> TokenCaller:
    app = request.app
    token = await tokens.authenticate_and_commit(app, routes._bearer(request))
    async with app.state.sessionmaker() as db:
        owner = await db.get(User, token.owner_id)
    if owner is None or owner.disabled_at is not None:  # as /v1: one sentence for every case
        raise OutsideRefused(401, tokens.BAD_TOKEN)
    if not routes._rate_ok(app, token.id):  # ids differ by prefix: one count with keys' is safe
        raise OutsideRefused(429, TOO_FAST_TOKEN, RETRY_AFTER_S)
    return TokenCaller(token=token, owner_id=token.owner_id)


class KeyGuard:
    def __init__(
        self,
        inner: ASGIApp,
        *,
        require_key: bool = True,
        mode: Literal["key", "token"] = "key",
    ) -> None:
        if mode == "token" and not require_key:
            raise ValueError("a token guard always needs its token")
        self.inner = inner
        self.require_key = require_key
        self.mode = mode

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
        request = Request(scope, receive)
        if not self.require_key:
            await self._card(scope, receive, send, request, _slug(scope))
            return
        try:
            who: Caller | TokenCaller
            if self.mode == "token":
                who = await _token_caller(request)
            else:
                who = await _key_caller(request, _slug(scope))
            body = await routes._raw_body(request)
        except OutsideRefused as exc:
            await routes._refused(exc)(scope, receive, send)
            return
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
