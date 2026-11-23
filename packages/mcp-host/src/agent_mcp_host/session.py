"""One MCP tool call in its own session (ADR 0009 §4, #102; moved here for #115).

Shared by the worker (for HTTP MCP servers, and stdio ones in development) and the
bridge that runs a stdio server inside a run's sandbox. Each call opens its own
session, so nothing is shared between calls, runs or tenants:

* **Only the catalog's tools.** `binding` names the tool. The server must offer it,
  and its input schema must take every input the catalog declares (`declared`); if
  not, the call fails before anything is sent. Other tools are never called.
* **No prompts, resources, sampling, elicitation or roots.** The session offers the
  server none of these; a server that asks is refused by the SDK.
* **The credential per call:** an `Authorization` header over HTTP, or the
  `AGENT_BUILDER_CREDENTIAL` environment variable for a stdio process, which gets
  only the SDK's safe environment (PATH, HOME, ...) and its own configured settings.
* **Errors** come back as `{ok: false, error: {code, message, retryable, sent}}`,
  with codes from Agent Builder's canonical set. A tool error whose text starts with
  a canonical code (`not_authenticated: ...`) maps to it; any other is
  `connector_error`. HTTP 401, 403 and 429 map as for pieces. A failure after the
  tool call was sent may have acted: `sent` is then true or unknown (None).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Literal

CREDENTIAL_ENV = "AGENT_BUILDER_CREDENTIAL"

# Agent Builder's canonical error codes (agent_spec.CanonicalError; a test keeps them
# in step). A tool error may lead with any of them.
CODES = {
    "approval_required",
    "budget_exceeded",
    "connection_required",
    "connector_error",
    "execution_cancelled",
    "execution_not_found",
    "execution_timed_out",
    "internal_error",
    "invalid_input",
    "limit_reached",
    "model_provider_error",
    "not_authenticated",
    "not_authorized",
    "rate_limited",
}


@dataclass(frozen=True)
class McpServer:
    """How to reach one MCP server. Operator configuration, never agent data."""

    transport: Literal["http", "stdio"]
    url: str | None = None  # http: the streamable HTTP endpoint, e.g. https://notes.internal/mcp
    command: tuple[str, ...] = ()  # stdio: the program and its arguments
    env: dict[str, str] = field(default_factory=dict)  # stdio: non-secret settings
    cwd: str | None = None
    timeout_seconds: float = 60.0

    def __post_init__(self) -> None:
        if self.transport == "http" and not (self.url or "").startswith(("https://", "http://")):
            raise ValueError("an HTTP MCP server needs its URL")
        if self.transport == "stdio" and not self.command:
            raise ValueError("a stdio MCP server needs its command")
        if CREDENTIAL_ENV in self.env:
            raise ValueError(f"{CREDENTIAL_ENV} is set per call, not in configuration")


class _NotSent(Exception):
    """Failed before the tool call left: the server never acted."""


async def call_tool(
    server: McpServer,
    *,
    binding: str,
    declared: list[str],
    idempotency_prop: str | None,
    arguments: dict[str, Any],
    secret: dict[str, Any],
) -> dict[str, Any]:
    """One tool call in its own session. Returns {ok, output} or {ok: false, error}."""
    import anyio

    sent = False
    try:
        with anyio.fail_after(server.timeout_seconds):
            async with _session(server, secret) as session:
                try:
                    await session.initialize()
                    tools = {t.name: t for t in (await session.list_tools()).tools}
                except Exception as exc:
                    raise _NotSent(str(exc)) from exc
                tool = tools.get(binding)
                if tool is None:
                    raise _NotSent(f"the server offers no tool '{binding}'")
                offered = set((tool.input_schema or {}).get("properties", {}))
                missing = set(declared) - offered
                if idempotency_prop:
                    missing |= {idempotency_prop} - offered
                if missing:
                    raise _NotSent(f"'{binding}' doesn't take {sorted(missing)}")
                sent = True
                result = await session.call_tool(binding, arguments)
    except _NotSent as exc:
        return _error("connector_error", str(exc), sent=False)
    except TimeoutError:
        return _error(
            "execution_timed_out",
            f"the MCP server didn't answer within {server.timeout_seconds:.0f}s",
            sent=None if sent else False,
            retryable=True,
        )
    except BaseException as exc:  # anyio groups wrap the transport's own errors
        return _transport_error(_innermost(exc), sent)
    if result.is_error:
        return _tool_error(_text(result))
    output = result.structured_content
    if output is None:
        output = _from_text(_text(result))
    return {"ok": True, "output": output}


async def list_tools(server: McpServer, secret: dict[str, Any]) -> list[dict[str, Any]]:
    """Every tool the server offers, as the protocol's JSON (for drafting a catalog
    entry, #217): name, description, inputSchema, outputSchema and annotations."""
    import anyio

    tools: list[dict[str, Any]] = []
    with anyio.fail_after(server.timeout_seconds):
        async with _session(server, secret) as session:
            await session.initialize()
            cursor = None
            while True:
                page = (
                    await session.list_tools(cursor=cursor)
                    if cursor
                    else await session.list_tools()
                )
                tools += [
                    t.model_dump(mode="json", by_alias=True, exclude_none=True) for t in page.tools
                ]
                cursor = page.next_cursor
                if not cursor:
                    return tools


def _session(server: McpServer, secret: dict[str, Any]) -> Any:
    from contextlib import asynccontextmanager

    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

    @asynccontextmanager
    async def open_session():  # type: ignore[no-untyped-def]
        # No sampling, elicitation or roots callbacks: the session offers none of them.
        if server.transport == "http":
            async with (
                create_mcp_http_client(headers=_headers(secret)) as http,
                streamable_http_client(server.url, http_client=http) as streams,  # type: ignore[arg-type]
                ClientSession(streams[0], streams[1]) as session,
            ):
                yield session
        else:
            params = StdioServerParameters(
                command=server.command[0],
                args=list(server.command[1:]),
                env={**server.env, CREDENTIAL_ENV: json.dumps(secret)},
                cwd=server.cwd,
            )
            with open("/dev/null", "w") as devnull:  # its stderr could hold what it was given
                async with (
                    stdio_client(params, errlog=devnull) as (read, write),
                    ClientSession(read, write) as session,
                ):
                    yield session

    return open_session()


def _headers(secret: dict[str, Any]) -> dict[str, str]:
    import base64

    if secret["type"] == "none":  # listing a server's tools without signing in (#217)
        return {}
    if secret["type"] == "api_key":
        return {"Authorization": f"Bearer {secret['api_key']}"}
    if secret["type"] == "oauth2":
        return {"Authorization": f"{secret.get('token_type') or 'Bearer'} {secret['access_token']}"}
    pair = f"{secret['username']}:{secret['password']}".encode()
    return {"Authorization": f"Basic {base64.b64encode(pair).decode()}"}


def _text(result: Any) -> str:
    return "\n".join(c.text for c in result.content if getattr(c, "type", None) == "text")


def _from_text(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError:
        return {"text": text}


_SDK_PREFIX = re.compile(r"^(?:Error executing tool [^:]+: )+")


def _tool_error(text: str) -> dict[str, Any]:
    text = _SDK_PREFIX.sub("", text.strip())  # the SDK's own wrapping, possibly nested
    head, _, rest = text.partition(":")
    if head.strip() in CODES:
        code, message = head.strip(), rest.strip() or head.strip()
    else:
        code, message = "connector_error", text or "the tool failed"
    # The server ran the tool and reported the failure: a definite outcome.
    return _error(code, message, sent=True, definite=True)


def _transport_error(exc: BaseException, sent: bool) -> dict[str, Any]:
    status = getattr(getattr(exc, "response", None), "status_code", None)
    if status in (401, 403):
        code = "not_authenticated" if status == 401 else "not_authorized"
        return _error(code, f"the MCP server returned {status}", sent=sent, status=status)
    if status == 429:
        return _error(
            "rate_limited", "the MCP server returned 429", sent=sent, status=status, retryable=True
        )
    message = f"the MCP server failed: {type(exc).__name__}: {str(exc)[:200]}"
    return _error("connector_error", message, sent=sent, status=status, retryable=True)


def _error(
    code: str,
    message: str,
    *,
    sent: bool | None,
    status: int | None = None,
    retryable: bool = False,
    definite: bool = False,
) -> dict[str, Any]:
    error: dict[str, Any] = {"code": code, "message": message, "retryable": retryable, "sent": sent}
    if status is not None:
        error["status"] = status
    elif definite:
        error["status"] = 422  # the tool's own answer: definite, like a provider's 4xx
    return {"ok": False, "error": error}


def _innermost(exc: BaseException) -> BaseException:
    while isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        exc = exc.exceptions[0]
    return exc
