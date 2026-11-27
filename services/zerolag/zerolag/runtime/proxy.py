"""The public address of deployed agents: `/agents/<slug>/{path}` streams to the agent's
container. No Zerolag login applies here: the agent's own bearer key does. Only an
allowlist of request headers is forwarded (never Zerolag's cookies), the upstream URL is
built from the slug's own container and a checked path, bodies are capped at 1 MB and
responses are streamed as they come (SSE for MCP included), with hop-by-hop headers and
cookies stripped.
"""

import logging
import re

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy import select
from starlette.background import BackgroundTask

from zerolag.runtime.models import AgentRuntime
from zerolag.runtime.target import RuntimeUnavailable

log = logging.getLogger(__name__)

MAX_BODY = 1024 * 1024
TIMEOUT_S = 120.0
METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"]

NOT_DEPLOYED_MESSAGE = "No agent is deployed at this address."
NOT_RUNNING_MESSAGE = "This agent isn't running right now."
TOO_LARGE_MESSAGE = "The request body is larger than 1 MB."
TIMEOUT_MESSAGE = "The agent didn't answer in time."

FORWARD_REQUEST = (
    "authorization",
    "content-type",
    "accept",
    "mcp-session-id",
    "mcp-protocol-version",
    "last-event-id",
)
# RFC 9110 §7.6.1 hop-by-hop headers, plus cookies: the agent shares Zerolag's origin, so
# it must not set cookies on it.
DROP_RESPONSE = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "proxy-connection",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
        "set-cookie",
    }
)
SLUG = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,38}[a-z0-9])?$")
SEGMENT = re.compile(r"^[A-Za-z0-9._~!$&'()*+,;=:@%-]+$")

router = APIRouter(tags=["agents"], include_in_schema=False)


class _TooLarge(Exception):
    pass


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
        body = await _read_body(request)
    except _TooLarge:
        return _error(413, TOO_LARGE_MESSAGE)

    app = request.app
    try:
        base = httpx.URL(await app.state.target.url(container))
    except RuntimeUnavailable:
        return _error(503, NOT_RUNNING_MESSAGE)
    # Only the path and query change: scheme, host and port stay the container's own.
    url = base.copy_with(path=agent_path, query=request.url.query.encode() or None)
    headers = {k: v for k, v in request.headers.items() if k.lower() in FORWARD_REQUEST}
    client: httpx.AsyncClient = app.state.agent_http
    upstream = client.build_request(
        request.method, url, headers=headers, content=body, timeout=TIMEOUT_S
    )
    try:
        response = await client.send(upstream, stream=True)
    except httpx.TimeoutException:
        return _error(504, TIMEOUT_MESSAGE)
    except httpx.TransportError:
        return _error(503, NOT_RUNNING_MESSAGE)

    # Headers the agent names in `Connection` are hop-by-hop too.
    named = {t.strip().lower() for t in response.headers.get("connection", "").split(",")}
    drop = DROP_RESPONSE | named
    out_headers = [(k, v) for k, v in response.headers.multi_items() if k.lower() not in drop]
    streaming = StreamingResponse(
        _relay(response),
        status_code=response.status_code,
        background=BackgroundTask(response.aclose),
    )
    # Raw bytes are relayed as is, so content-length and content-encoding stay true.
    streaming.raw_headers = [
        (k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in out_headers
    ]
    return streaming


async def _relay(response: httpx.Response):
    try:
        async for chunk in response.aiter_raw():
            yield chunk
    except httpx.HTTPError:
        log.info("an agent stream ended early")  # the client sees the stream stop
    finally:
        await response.aclose()  # also when the client goes away mid-stream


@router.api_route("/agents/{slug}", methods=METHODS)
async def agent_root(slug: str, request: Request):
    return await agent_proxy(slug, "", request)
