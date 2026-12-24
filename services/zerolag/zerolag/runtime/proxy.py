"""The public address of deployed agents: `/agents/<slug>/{path}` streams to the agent's
container. No Zerolag login applies here: the agent's own bearer key does (checked by the
agent), or the owner's use token.

- Use tokens: a `Bearer zlp_…` is checked here, never passed on. One that is live, has `use`
  and reaches this agent (its owner's own) is swapped for the agent's own key (kept sealed,
  `AgentRuntime.agent_key_sealed`) before the request goes on; the token's minute limit applies
  and each call is in its audit log (`use_agent`). Any other `zlp_` is refused (401) with the
  tokens' sentence; a deployment made before keys were sealed answers 409 until redeployed,
  and without ZEROLAG_SECRET_KEY tokens can't call agents at all (503).

- Requests: only an allowlist of headers is forwarded (never Zerolag's cookies); the
  upstream URL is the slug's own container plus a checked path; bodies are capped at 1 MB
  (2 MB + 64 KB for `POST …/v1/tasks`, a batch's items) and must arrive within the timeout.
- Time: an answer has `TIMEOUT_S` in all. An event stream (`text/event-stream`: MCP, a
  task's progress) has no total limit, only `STREAM_READ_TIMEOUT_S` between chunks, which
  an agent's keep-alives (every 15 s) satisfy.
- Responses are streamed as they come (SSE for MCP included). The agent answers on
  Zerolag's origin, so whatever it sends is defused: a sandboxing CSP and friends are set,
  HTML/SVG content types become plain text, binary answers download, auth challenges are
  always plain `Bearer` (no browser credential prompt), nothing is cached by anyone else,
  and headers that act on the origin (cookies, service workers, clear-site-data, CORS,
  refresh, off-agent redirects) are dropped, as are hop-by-hop headers. Level 1 agents are
  called server-to-server, so no CORS header of the agent's gets through.
- A task container being moved inside Zerolag (its project in `task_moves`, while the deploy
  waits for its tasks) takes no new task: `POST /v1/tasks`, an MCP `start_task` call and an
  A2A message are answered 503 with the template's draining sentence here, before they reach
  it; everything else (reading tasks, events, cancelling) still does.
- A native agent (chat and io inside Zerolag: its container is a `native/…` scope name) is
  reached in-process through the native router (`app.state.native_http`), after the same
  checks; its path follows the scope name. Every rule here applies to it the same way.
- Its own HTTP client: no cookie jar (one caller's agent cookies never reach another) and
  a connection pool apart from Zerolag's internal calls to agents, plus a per-agent cap on
  requests in flight. An event stream gives its in-flight slot back once its headers arrive
  and counts against a budget of its own (`MAX_STREAMS` per agent).

The timeouts are read when a request comes in, so tests can shorten them.
"""

import asyncio
import http.cookiejar
import json
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import httpx
from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy import select
from starlette.background import BackgroundTask

from zerolag.agents.scope import is_native
from zerolag.agents.task.messages import DRAINING
from zerolag.proxy.tokens import hash_token
from zerolag.runtime.models import AgentRuntime
from zerolag.runtime.target import RuntimeUnavailable

log = logging.getLogger(__name__)

MAX_BODY = 1024 * 1024
MAX_TASK_BODY = 2 * 1024 * 1024 + 64 * 1024  # POST …/v1/tasks: a batch's 2 MB of items
TIMEOUT_S = 150.0  # a tool agent's run can take about 2 minutes; the same as the agent call
STREAM_READ_TIMEOUT_S = 60.0  # an event stream: the longest wait for its next chunk
MAX_STREAMS = 50  # per agent: event streams open at once
BODY_TIMEOUT_S = 120.0  # the whole inbound body must arrive within this
MAX_IN_FLIGHT = 20  # per agent
LIMITS = httpx.Limits(max_connections=200, max_keepalive_connections=50)
METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"]

NOT_DEPLOYED_MESSAGE = "No agent is deployed at this address."
NOT_RUNNING_MESSAGE = "This agent isn't running right now."
TOO_LARGE_MESSAGE = "The request body is larger than 1 MB."
TASK_TOO_LARGE_MESSAGE = "The request body is larger than 2 MB."
SLOW_BODY_MESSAGE = "The request body took too long to arrive."
TIMEOUT_MESSAGE = "The agent didn't answer in time."
BUSY_MESSAGE = "This agent is busy — try again shortly."
REDEPLOY_MESSAGE = "Redeploy this agent once so tokens can call it."
NO_SECRET_KEY_MESSAGE = "Tokens can't call agents until Zerolag has a secret key set."
USE_CALL = "use_agent"  # a use token's call, in its audit log

FORWARD_REQUEST = (
    "authorization",
    "x-user-id",  # who a memory agent is talking to (the caller's own users)
    "content-type",
    "accept",
    "mcp-session-id",
    "mcp-protocol-version",
    "last-event-id",
    # A2A 1.0: a server without `A2A-Version` falls back to 0.3 and refuses 1.0 methods.
    "a2a-version",
    "a2a-extensions",
    "x-a2a-extensions",
)
# Only these agent response headers reach the caller (after the rewrites below); every
# other one is dropped, so origin-wide headers (HSTS, NEL, Report-To, Alt-Svc, Link,
# Set-Cookie, Clear-Site-Data, Service-Worker-Allowed, Refresh…) can never get through.
ALLOW_RESPONSE = frozenset(
    {
        "content-type",
        "content-length",
        "content-encoding",
        "etag",
        "last-modified",
        "vary",
        "location",
        "mcp-session-id",
        "www-authenticate",
        "retry-after",
        "a2a-version",
        "a2a-extensions",
    }
)
# Set on every response from this route (the agent's or Zerolag's own errors).
SECURITY_HEADERS = (
    ("content-security-policy", "sandbox; default-src 'none'; frame-ancestors 'none'"),
    ("x-content-type-options", "nosniff"),
    ("referrer-policy", "no-referrer"),
    ("cross-origin-resource-policy", "same-origin"),
)
# Agents serve JSON, SSE and plain text; any other type could render on Zerolag's origin.
ALLOW_TYPES = frozenset(
    {"application/json", "text/event-stream", "text/plain", "application/octet-stream"}
)
JSON_SUFFIX = re.compile(r"^application/[a-z0-9][a-z0-9.+-]*\+json$")
ESSENCE = re.compile(r"^[a-z0-9!#$&^_.+-]+/[a-z0-9!#$&^_.+-]+$")
# One `; name=value` parameter (the value a token or a quoted string).
PARAM = re.compile(r';[ \t]*([A-Za-z0-9!#$%&\'*+.^_`|~-]+)=("(?:[^"\\]|\\.)*"|[^;"\s]*)[ \t]*')
UTF8 = "utf-8"
PLAIN = "text/plain; charset=utf-8"
MISSING_TYPE = "application/octet-stream"
PRIVATE = "private, no-store"
# Only Bearer: Basic/Digest/Negotiate/NTLM would prompt for credentials on Zerolag's origin.
CHALLENGE = "Bearer"
DOWNLOAD = 'attachment; filename="response.bin"'
# A Location may hold only these characters: no `%` (encoded dot segments), no `\`, no
# whitespace or control characters (stripped by URL parsers), nothing non-ASCII.
LOCATION_CHARS = re.compile(r"^[A-Za-z0-9\-._~!$&'()*+,;=:@/?#]+$")
SLUG = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,38}[a-z0-9])?$")
# No `%`: a decoded segment holding `%` was double-encoded (`%252e` -> `%2e`).
SEGMENT = re.compile(r"^[A-Za-z0-9._~!$&'()*+,;=:@-]+$")


class _NoCookies(http.cookiejar.CookiePolicy):
    """Never store an agent's cookie and never send one."""

    netscape = True
    rfc2965 = False
    hide_cookie2 = True

    def set_ok(self, cookie: Any, request: Any) -> bool:
        return False

    def return_ok(self, cookie: Any, request: Any) -> bool:
        return False

    def domain_return_ok(self, domain: str, request: Any) -> bool:
        return False

    def path_return_ok(self, path: str, request: Any) -> bool:
        return False


def no_cookies() -> http.cookiejar.CookieJar:
    """A cookie jar that keeps nothing: for every client that talks to agents."""
    return http.cookiejar.CookieJar(policy=_NoCookies())


def make_client(transport: httpx.AsyncBaseTransport | None = None) -> httpx.AsyncClient:
    """The proxy's client: no cookie jar, no HTTP(S)_PROXY from the environment, its own
    pool (unless a transport is given)."""
    kw: dict[str, Any] = {"cookies": no_cookies(), "timeout": TIMEOUT_S, "trust_env": False}
    if transport is not None:
        return httpx.AsyncClient(transport=transport, **kw)
    return httpx.AsyncClient(limits=LIMITS, **kw)


def init_state(app: FastAPI) -> None:
    app.state.task_moves = set()  # project ids of task containers being moved (no new tasks)
    app.state.proxy_http = None  # made on first use
    app.state.proxy_in_flight = {}  # slug -> requests in flight
    app.state.proxy_streams = {}  # slug -> event streams open


def _client(app: FastAPI) -> httpx.AsyncClient:
    if getattr(app.state, "proxy_http", None) is None:
        # Test targets serve containers through a transport of their own.
        app.state.proxy_http = make_client(getattr(app.state.target, "transport", None))
    return app.state.proxy_http


async def shutdown(app: FastAPI) -> None:
    client = getattr(app.state, "proxy_http", None)
    if client is not None:
        app.state.proxy_http = None
        await client.aclose()


router = APIRouter(tags=["agents"], include_in_schema=False)


class _TooLarge(Exception):
    pass


def _location(value: str, slug: str) -> bool:
    """Only redirects that stay inside this agent's own address are passed on: a
    root-relative path, with no dot segments, empty segments or characters a URL parser
    would decode or strip, under `/agents/<slug>/`."""
    if not LOCATION_CHARS.fullmatch(value) or not value.startswith("/") or "//" in value:
        return False
    path = re.split(r"[?#]", value, maxsplit=1)[0]
    if any(seg in (".", "..") for seg in path.split("/")):
        return False
    return path.startswith(f"/agents/{slug}/")


def _content_type(values: list[str]) -> str:
    """The type a browser would use (Fetch takes the last of a comma-separated list), kept
    only when it is one of the agent types and unambiguous; anything else is plain text."""
    items = [i.strip() for v in values for i in v.split(",") if i.strip()]
    if not items:
        return MISSING_TYPE
    essences = {i.split(";", 1)[0].strip().lower() for i in items}
    if len(essences) != 1:
        return PLAIN  # conflicting types: never let a browser pick one
    essence = essences.pop()
    if not ESSENCE.fullmatch(essence) or not (
        essence in ALLOW_TYPES or JSON_SUFFIX.fullmatch(essence)
    ):
        return PLAIN
    return f"{essence}; charset={UTF8}" if _utf8(items[-1]) else essence


def _utf8(item: str) -> bool:
    """Whether the type's parameters say exactly one charset, and it is UTF-8. Any other
    charset (UTF-7 and friends can smuggle markup past a reader), a duplicate one, or a
    parameter list that doesn't parse leaves the charset out."""
    params = item.split(";", 1)[1] if ";" in item else ""
    if not params:
        return False
    params = ";" + params
    charsets: list[str] = []
    pos = 0
    while pos < len(params):
        m = PARAM.match(params, pos)
        if m is None:
            return False
        if m.group(1).lower() == "charset":
            charsets.append(m.group(2).strip('"').lower())
        pos = m.end()
    return charsets == [UTF8]


def _value(raw: bytes) -> bytes | None:
    """A header value safe to send on: printable ASCII (and tabs) only; anything else
    (CR, LF, NUL, non-ASCII such as UTF-8) drops the header."""
    if any((c < 0x20 and c != 0x09) or c >= 0x7F for c in raw):
        return None
    return raw


def _response_headers(response: httpx.Response, slug: str) -> list[tuple[bytes, bytes]]:
    out: list[tuple[bytes, bytes]] = []
    types: list[str] = []
    challenged = False
    # RFC 9112 6.3: with a transfer-encoding, any content-length is wrong; never relay it.
    chunked = "transfer-encoding" in response.headers
    for raw_name, raw_value in response.headers.raw:
        name = raw_name.decode("latin-1").lower()
        if name not in ALLOW_RESPONSE:
            continue
        if name == "content-type":
            types.append(raw_value.decode("latin-1"))
            continue
        if name == "www-authenticate":
            challenged = True  # replaced below
            continue
        if name == "content-length" and chunked:
            continue
        if name == "location" and not _location(raw_value.decode("latin-1"), slug):
            continue
        value = _value(raw_value)
        if value is not None:
            out.append((name.encode(), value))
    if types or response.status_code not in (204, 304):
        served = _content_type(types)
        out.append((b"content-type", served.encode()))
        if served.split(";")[0] == MISSING_TYPE:  # bytes of unknown kind are saved, never shown
            out.append((b"content-disposition", DOWNLOAD.encode()))
        elif served.startswith("text/event-stream"):  # a buffering proxy would stall it
            out.append((b"x-accel-buffering", b"no"))
    if challenged:
        out.append((b"www-authenticate", CHALLENGE.encode()))
    # Agent answers are per caller (and keyed): never stored by a shared cache.
    out.append((b"cache-control", PRIVATE.encode()))
    out.extend((k.encode(), v.encode()) for k, v in SECURITY_HEADERS)
    # Raw bytes are relayed as is, so content-length and content-encoding stay true.
    return out


def _error(status: int, detail: str, retry_after: int | None = None) -> JSONResponse:
    headers = dict(SECURITY_HEADERS)
    if status == 401:
        headers["www-authenticate"] = CHALLENGE
    if retry_after is not None:
        headers["retry-after"] = str(retry_after)
    return JSONResponse({"detail": detail}, status_code=status, headers=headers)


def _safe_path(path: str) -> str | None:
    """The agent-side path, or None when it could step outside the agent's own root (`..`,
    `.`, empty segments, backslashes, control characters or a scheme)."""
    if path == "":
        return "/"
    segments = path.split("/")
    # One trailing slash is fine (`/agents/x/v1/runs/`); any other empty segment is not.
    body = segments[:-1] if segments[-1] == "" else segments
    for seg in body:
        if seg in ("", ".", "..") or not SEGMENT.fullmatch(seg):
            return None
    return "/" + path


def _is_task_create(method: str, agent_path: str) -> bool:
    return method == "POST" and agent_path in ("/v1/tasks", "/v1/tasks/")


# A2A methods that start a task (a2a-sdk 1.x names, and the 0.3 ones).
_A2A_STARTS = frozenset({"SendMessage", "SendStreamingMessage", "message/send", "message/stream"})


def _starts_task(method: str, agent_path: str, body: bytes) -> bool:
    """Whether the request would start a task on a task agent: REST, MCP or A2A."""
    if _is_task_create(method, agent_path):
        return True
    path = agent_path.rstrip("/")
    if method != "POST" or path not in ("/mcp", "/a2a"):
        return False
    try:
        message = json.loads(body)
    except ValueError:
        return False
    for call in message if isinstance(message, list) else [message]:
        if not isinstance(call, dict):
            continue
        params = call.get("params")
        if path == "/a2a" and call.get("method") in _A2A_STARTS:
            return True
        if (
            path == "/mcp"
            and call.get("method") == "tools/call"
            and isinstance(params, dict)
            and params.get("name") == "start_task"
        ):
            return True
    return False


async def _read_body(request: Request, max_body: int = MAX_BODY) -> bytes:
    declared = request.headers.get("content-length")
    if declared is not None:
        try:
            if int(declared) > max_body:
                raise _TooLarge
        except ValueError:
            raise _TooLarge from None
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > max_body:
            raise _TooLarge
        chunks.append(chunk)
    return b"".join(chunks)


@dataclass(frozen=True)
class _Deployed:
    container: str
    project_id: str
    owner_id: str
    key_hash: str | None
    key_sealed: str | None = field(repr=False)


async def _deployed(request: Request, slug: str) -> _Deployed | None:
    if not SLUG.fullmatch(slug):
        return None
    async with request.app.state.sessionmaker() as s:
        row = await s.execute(
            select(
                AgentRuntime.deployed_container,
                AgentRuntime.deployed_status,
                AgentRuntime.project_id,
                AgentRuntime.owner_id,
                AgentRuntime.agent_key_hash,
                AgentRuntime.agent_key_sealed,
            ).where(AgentRuntime.slug == slug)
        )
        found = row.first()
    if found is None:
        return None
    container, status, project_id, owner_id, key_hash, key_sealed = found
    if not container or status in ("none", "stopped"):
        return None
    return _Deployed(container, project_id, owner_id, key_hash, key_sealed)


def _credential(value: str) -> str:
    """The credential part of an Authorization value (after its scheme, if it has one)."""
    scheme, _, rest = value.strip().partition(" ")
    return rest.strip() if rest.strip() else scheme


def _bearer(request: Request) -> str | None:
    scheme, _, value = request.headers.get("authorization", "").partition(" ")
    return value.strip() if scheme.lower() == "bearer" and value.strip() else None


async def _use_token_key(request: Request, agent: _Deployed, bearer: str) -> str:
    """The agent's own key, for a use token that may call it. Raises OutsideRefused: 401 for
    any token that isn't live, lacks `use` or doesn't reach this agent; 409 when the
    deployment has no sealed key yet. Like the agent's own key, no per-minute limit applies
    here (spend still meets the owner's daily cap). Its last use is committed, and every call
    of a live token is recorded (`use_agent`) before the answer, a minute's `done` calls as one
    row (`audit.record_call(coalesce=True)`)."""
    # Lazy: the outside package imports this module.
    from zerolag.assistant.runtime import unseal
    from zerolag.connections.crypto import ConnectionsError
    from zerolag.outside import audit, tokens
    from zerolag.outside.keys import OutsideRefused

    app = request.app
    token = await tokens.authenticate_and_commit(app, bearer)  # 401 when it isn't live
    yours = token.owner_id == agent.owner_id
    try:
        async with app.state.sessionmaker() as db:
            await tokens.owner_live(db, token)
        if not tokens.can_use(token, agent.owner_id, agent.project_id):
            raise OutsideRefused(401, tokens.BAD_TOKEN)
        if not app.state.settings.zerolag_secret_key.get_secret_value():
            raise OutsideRefused(503, NO_SECRET_KEY_MESSAGE)  # a redeploy wouldn't help
        try:
            key = unseal(agent.key_sealed, app.state.settings) if agent.key_sealed else None
        except (ConnectionsError, ValueError):  # sealed with another secret key
            key = None
        if not isinstance(key, str) or hash_token(key) != agent.key_hash:
            raise OutsideRefused(409, REDEPLOY_MESSAGE)
    except OutsideRefused as exc:
        # Another owner's agent is never named in this token's log.
        project_id = agent.project_id if yours else None
        await audit.record_call(app, token, USE_CALL, "refused", exc.status, project_id)
        raise
    await audit.record_call(app, token, USE_CALL, "done", 200, agent.project_id, coalesce=True)
    return key


@router.api_route("/agents/{slug}/{path:path}", methods=METHODS)
async def agent_proxy(slug: str, path: str, request: Request):
    from zerolag.outside.keys import OutsideRefused  # lazy: outside imports this module
    from zerolag.outside.tokens import BAD_TOKEN, TOKEN_PREFIX

    agent = await _deployed(request, slug)
    if agent is None:
        return _error(404, NOT_DEPLOYED_MESSAGE)
    container = agent.container
    agent_path = _safe_path(path)
    if agent_path is None:
        return _error(404, NOT_DEPLOYED_MESSAGE)
    agent_key: str | None = None  # in place of a use token
    given = request.headers.getlist("authorization")
    if any(_credential(v).startswith(TOKEN_PREFIX) for v in given):
        # Only one well-formed `Bearer zlp_…`; a token is never passed on in any other shape.
        bearer = _bearer(request)
        if len(given) != 1 or not (bearer and bearer.startswith(TOKEN_PREFIX)):
            return _error(401, BAD_TOKEN)
        try:
            agent_key = await _use_token_key(request, agent, bearer)
        except OutsideRefused as exc:
            return _error(exc.status, exc.sentence, exc.retry_after)
    task_create = _is_task_create(request.method, agent_path)
    try:
        async with asyncio.timeout(BODY_TIMEOUT_S):
            body = await _read_body(request, MAX_TASK_BODY if task_create else MAX_BODY)
    except _TooLarge:
        return _error(413, TASK_TOO_LARGE_MESSAGE if task_create else TOO_LARGE_MESSAGE)
    except TimeoutError:
        return _error(408, SLOW_BODY_MESSAGE)

    app = request.app
    native = is_native(container)
    moving = getattr(app.state, "task_moves", set())
    if not native and agent.project_id in moving and _starts_task(request.method, agent_path, body):
        return _error(503, DRAINING)
    try:
        base = httpx.URL(await app.state.target.url(container))
    except RuntimeUnavailable:
        return _error(503, NOT_RUNNING_MESSAGE)
    # Only the path and query change: scheme, host and port stay the container's own. A
    # native agent's path follows its name on the router.
    url = base.copy_with(
        path=base.path + agent_path if native else agent_path,
        query=request.url.query.encode() or None,
    )
    headers = {k: v for k, v in request.headers.items() if k.lower() in FORWARD_REQUEST}
    if agent_key is not None:  # the container never sees the token
        headers = {k: v for k, v in headers.items() if k.lower() != "authorization"}
        headers["authorization"] = f"Bearer {agent_key}"

    timeout_s, stream_read_s = TIMEOUT_S, STREAM_READ_TIMEOUT_S
    release = _take(app.state.proxy_in_flight, slug, MAX_IN_FLIGHT)
    if release is None:
        return _error(429, BUSY_MESSAGE)

    client = app.state.native_http if native else _client(app)
    upstream = client.build_request(
        request.method, url, headers=headers, content=body, timeout=timeout_s
    )
    deadline = asyncio.get_running_loop().time() + timeout_s
    try:
        async with asyncio.timeout_at(deadline):
            response = await client.send(upstream, stream=True)
    except (httpx.TimeoutException, TimeoutError):
        release()
        return _error(504, TIMEOUT_MESSAGE)
    except httpx.TransportError:
        release()
        return _error(503, NOT_RUNNING_MESSAGE)
    except BaseException:
        release()
        raise

    async def done() -> None:
        release()
        await response.aclose()

    try:
        raw_headers = _response_headers(response, slug)
        if _is_event_stream(raw_headers):
            # Long-lived: off the in-flight budget, onto the streams one; no total limit.
            release()
            release = _take(app.state.proxy_streams, slug, MAX_STREAMS)
            if release is None:
                release = _nothing
                await response.aclose()
                return _error(429, BUSY_MESSAGE)
            relay = _relay(response, release, idle=stream_read_s)
        else:
            relay = _relay(response, release, deadline=deadline)
        streaming = StreamingResponse(
            relay,
            status_code=response.status_code,
            background=BackgroundTask(done),
        )
        streaming.raw_headers = raw_headers
    except BaseException:
        await done()  # never leak the slot or the upstream connection
        raise
    return streaming


def _take(counts: dict[str, int], slug: str, cap: int) -> Callable[[], None] | None:
    """A slot of `counts[slug]` (None when `cap` are taken), and the call that gives it
    back (once, however often it is called)."""
    if counts.get(slug, 0) >= cap:
        return None
    counts[slug] = counts.get(slug, 0) + 1
    released = False

    def release() -> None:
        nonlocal released
        if not released:
            released = True
            left = counts.get(slug, 1) - 1
            if left > 0:
                counts[slug] = left
            else:
                counts.pop(slug, None)

    return release


def _nothing() -> None:
    pass


def _is_event_stream(raw_headers: list[tuple[bytes, bytes]]) -> bool:
    return any(k == b"content-type" and v.startswith(b"text/event-stream") for k, v in raw_headers)


async def _relay(
    response: httpx.Response,
    release: Callable[[], None],
    *,
    deadline: float | None = None,
    idle: float | None = None,
):
    """The agent's body as it comes: by `deadline` (loop time) in all, or with at most
    `idle` seconds between chunks. Past either, the stream just stops."""
    chunks = response.aiter_raw()
    try:
        while True:
            limit = asyncio.timeout_at(deadline) if deadline is not None else asyncio.timeout(idle)
            try:
                async with limit:
                    chunk = await anext(chunks)
            except StopAsyncIteration:
                break
            yield chunk
    except httpx.HTTPError:
        log.info("an agent stream ended early")  # the client sees the stream stop
    except TimeoutError:
        log.info("an agent answer took too long; cut off")
    finally:
        release()
        await response.aclose()  # also when the client goes away mid-stream


@router.api_route("/agents/{slug}", methods=METHODS)
async def agent_root(slug: str, request: Request):
    return await agent_proxy(slug, "", request)
