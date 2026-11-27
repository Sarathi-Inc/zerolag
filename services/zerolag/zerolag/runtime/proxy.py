"""The public address of deployed agents: `/agents/<slug>/{path}` streams to the agent's
container. No Zerolag login applies here: the agent's own bearer key does.

- Requests: only an allowlist of headers is forwarded (never Zerolag's cookies); the
  upstream URL is the slug's own container plus a checked path; bodies are capped at 1 MB
  and must arrive within the timeout.
- Responses are streamed as they come (SSE for MCP included). The agent answers on
  Zerolag's origin, so whatever it sends is defused: a sandboxing CSP and friends are set,
  HTML/SVG content types become plain text, and headers that act on the origin (cookies,
  service workers, clear-site-data, credentialed CORS, refresh, off-agent redirects) are
  dropped, as are hop-by-hop headers.
- Its own HTTP client: no cookie jar (one caller's agent cookies never reach another) and
  a connection pool apart from Zerolag's internal calls to agents, plus a per-agent cap on
  requests in flight.
"""

import asyncio
import http.cookiejar
import logging
import re
from collections.abc import Callable
from typing import Any

import httpx
from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy import select
from starlette.background import BackgroundTask

from zerolag.runtime.models import AgentRuntime
from zerolag.runtime.target import RuntimeUnavailable

log = logging.getLogger(__name__)

MAX_BODY = 1024 * 1024
TIMEOUT_S = 120.0
BODY_TIMEOUT_S = TIMEOUT_S  # the whole inbound body must arrive within this
MAX_IN_FLIGHT = 20  # per agent
LIMITS = httpx.Limits(max_connections=200, max_keepalive_connections=50)
METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"]

NOT_DEPLOYED_MESSAGE = "No agent is deployed at this address."
NOT_RUNNING_MESSAGE = "This agent isn't running right now."
TOO_LARGE_MESSAGE = "The request body is larger than 1 MB."
SLOW_BODY_MESSAGE = "The request body took too long to arrive."
TIMEOUT_MESSAGE = "The agent didn't answer in time."
BUSY_MESSAGE = "This agent is busy — try again shortly."

FORWARD_REQUEST = (
    "authorization",
    "content-type",
    "accept",
    "mcp-session-id",
    "mcp-protocol-version",
    "last-event-id",
)
DROP_RESPONSE = frozenset(
    {
        # RFC 9110 §7.6.1 hop-by-hop
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "proxy-connection",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
        # act on Zerolag's origin
        "set-cookie",
        "set-cookie2",
        "service-worker-allowed",
        "clear-site-data",
        "refresh",
        "access-control-allow-credentials",
        "content-security-policy",
        "content-security-policy-report-only",
        # set by Zerolag below, or by its own server
        "x-content-type-options",
        "referrer-policy",
        "cross-origin-resource-policy",
        "date",
        "server",
    }
)
# Set on every proxied response, whatever the agent sent.
SECURITY_HEADERS = (
    ("content-security-policy", "sandbox; default-src 'none'; frame-ancestors 'none'"),
    ("x-content-type-options", "nosniff"),
    ("referrer-policy", "no-referrer"),
    ("cross-origin-resource-policy", "same-origin"),
)
# Agents serve JSON and SSE; a document type would render on Zerolag's origin.
RENDERED_TYPES = frozenset({"text/html", "application/xhtml+xml", "image/svg+xml"})
PLAIN = "text/plain; charset=utf-8"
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


def make_client(transport: httpx.AsyncBaseTransport | None = None) -> httpx.AsyncClient:
    """The proxy's client: no cookie jar, its own pool (unless a transport is given)."""
    jar = http.cookiejar.CookieJar(policy=_NoCookies())
    if transport is not None:
        return httpx.AsyncClient(transport=transport, cookies=jar, timeout=TIMEOUT_S)
    return httpx.AsyncClient(limits=LIMITS, cookies=jar, timeout=TIMEOUT_S)


def init_state(app: FastAPI) -> None:
    app.state.proxy_http = None  # made on first use
    app.state.proxy_in_flight = {}  # slug -> requests in flight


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
    """Only redirects that stay inside this agent's own address are passed on."""
    prefix = f"/agents/{slug}/"
    rest = value[len(prefix) :]
    return (
        value.startswith(prefix)
        and "\\" not in value
        and "//" not in value
        and not any(seg in (".", "..") for seg in rest.split("?")[0].split("/"))
    )


def _response_headers(response: httpx.Response, slug: str) -> list[tuple[bytes, bytes]]:
    # Headers the agent names in `Connection` are hop-by-hop too.
    named = {t.strip().lower() for t in response.headers.get("connection", "").split(",")}
    drop = DROP_RESPONSE | named
    out: list[tuple[str, str]] = []
    has_type = False
    for k, v in response.headers.multi_items():
        name = k.lower()
        if name in drop:
            continue
        if name == "location" and not _location(v, slug):
            continue
        if name == "content-type":
            has_type = True
            if v.split(";")[0].strip().lower() in RENDERED_TYPES:
                v = PLAIN
        out.append((name, v))
    if not has_type and response.status_code not in (204, 304):
        out.append(("content-type", "application/octet-stream"))
    out.extend(SECURITY_HEADERS)
    # Raw bytes are relayed as is, so content-length and content-encoding stay true.
    return [(k.encode("latin-1"), v.encode("latin-1")) for k, v in out]


def _error(status: int, detail: str) -> JSONResponse:
    return JSONResponse({"detail": detail}, status_code=status)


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


async def _read_body(request: Request) -> bytes:
    declared = request.headers.get("content-length")
    if declared is not None:
        try:
            if int(declared) > MAX_BODY:
                raise _TooLarge
        except ValueError:
            raise _TooLarge from None
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_BODY:
            raise _TooLarge
        chunks.append(chunk)
    return b"".join(chunks)


async def _container(request: Request, slug: str) -> str | None:
    if not SLUG.fullmatch(slug):
        return None
    async with request.app.state.sessionmaker() as s:
        row = await s.execute(
            select(AgentRuntime.deployed_container, AgentRuntime.deployed_status).where(
                AgentRuntime.slug == slug
            )
        )
        found = row.first()
    if found is None:
        return None
    container, status = found
    if not container or status in ("none", "stopped"):
        return None
    return container


@router.api_route("/agents/{slug}/{path:path}", methods=METHODS)
async def agent_proxy(slug: str, path: str, request: Request):
    container = await _container(request, slug)
    if container is None:
        return _error(404, NOT_DEPLOYED_MESSAGE)
    agent_path = _safe_path(path)
    if agent_path is None:
        return _error(404, NOT_DEPLOYED_MESSAGE)
    try:
        async with asyncio.timeout(BODY_TIMEOUT_S):
            body = await _read_body(request)
    except _TooLarge:
        return _error(413, TOO_LARGE_MESSAGE)
    except TimeoutError:
        return _error(408, SLOW_BODY_MESSAGE)

    app = request.app
    try:
        base = httpx.URL(await app.state.target.url(container))
    except RuntimeUnavailable:
        return _error(503, NOT_RUNNING_MESSAGE)
    # Only the path and query change: scheme, host and port stay the container's own.
    url = base.copy_with(path=agent_path, query=request.url.query.encode() or None)
    headers = {k: v for k, v in request.headers.items() if k.lower() in FORWARD_REQUEST}

    in_flight: dict[str, int] = app.state.proxy_in_flight
    if in_flight.get(slug, 0) >= MAX_IN_FLIGHT:
        return _error(429, BUSY_MESSAGE)
    in_flight[slug] = in_flight.get(slug, 0) + 1
    released = False

    def release() -> None:
        nonlocal released
        if not released:
            released = True
            left = in_flight.get(slug, 1) - 1
            if left > 0:
                in_flight[slug] = left
            else:
                in_flight.pop(slug, None)

    client = _client(app)
    upstream = client.build_request(
        request.method, url, headers=headers, content=body, timeout=TIMEOUT_S
    )
    try:
        response = await client.send(upstream, stream=True)
    except httpx.TimeoutException:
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

    streaming = StreamingResponse(
        _relay(response, release), status_code=response.status_code, background=BackgroundTask(done)
    )
    streaming.raw_headers = _response_headers(response, slug)
    return streaming


async def _relay(response: httpx.Response, release: Callable[[], None]):
    try:
        async for chunk in response.aiter_raw():
            yield chunk
    except httpx.HTTPError:
        log.info("an agent stream ended early")  # the client sees the stream stop
    finally:
        release()
        await response.aclose()  # also when the client goes away mid-stream


@router.api_route("/agents/{slug}", methods=METHODS)
async def agent_root(slug: str, request: Request):
    return await agent_proxy(slug, "", request)
