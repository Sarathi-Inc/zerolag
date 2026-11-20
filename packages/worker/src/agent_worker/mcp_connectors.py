"""Custom connectors as MCP servers, behind the same interface as pieces (ADR 0009 §4, #102).

An MCP connector's catalog entry names its server (`source`); the deployment says how
to reach it, with an `McpServer`: streamable HTTP at a URL, or a command started over
stdio. Each call opens its own session, so nothing is shared between calls, runs or
tenants:

* **Only the catalog's tools.** The action's `binding` names the tool. The server must
  offer it, and its input schema must take every input the catalog declares; if not,
  the call fails before anything is sent. Other tools are never called.
* **No prompts, resources, sampling, elicitation or roots.** The session offers the
  server none of these; a server that asks is refused by the SDK.
* **The credential per call:** an `Authorization` header over HTTP, or the
  `AGENT_BUILDER_CREDENTIAL` environment variable for a stdio process, which gets
  only the SDK's safe environment (PATH, HOME, ...) and its own configured settings,
  never the worker's.
* **Results are data, never instructions** (§17): the structured result (or the
  text content) becomes the node's output and is checked against its output schema.
  Nothing in a result is executed or followed.
* **In a sandbox** (#115): with a sandbox launcher, a run's stdio servers run in its
  sandbox, each from its own signed image, and calls go through the gateway to the
  MCP host there (packages/mcp-host). The session logic below is the host's.
* **Errors:** a tool error whose text starts with a canonical code
  (`not_authenticated: ...`) maps to that code; any other tool error is
  `connector_error`. HTTP 401 and 403 from the server map as for pieces. A failure
  after the tool call was sent may have acted: for a write, the outcome is unknown.
"""

from __future__ import annotations

from typing import Any

from agent_engine import ConnectorCall
from agent_mcp_host.session import CREDENTIAL_ENV, McpServer
from agent_mcp_host.session import call_tool as _host_call

__all__ = ["CREDENTIAL_ENV", "McpServer", "call_tool", "tool_request"]


def tool_request(action: Any, call: ConnectorCall, secret: dict[str, Any]) -> dict[str, Any]:
    """What one tool call needs, for the session here or the MCP host in a sandbox."""
    arguments = dict(call.input)
    if action.idempotency_prop:
        arguments[action.idempotency_prop] = call.idempotency_key
    return {
        "binding": action.binding,
        "declared": sorted(action.input_schema.get("properties", {})),
        "idempotency_prop": action.idempotency_prop,
        "arguments": arguments,
        "secret": secret,
    }


async def call_tool(
    server: McpServer, entry: Any, action: Any, call: ConnectorCall, credential: Any
) -> dict[str, Any]:
    """One tool call in its own session. Returns {ok, output} or {ok: false, error}."""
    from .connectors import _runtime_credential

    return await _host_call(server, **tool_request(action, call, _runtime_credential(credential)))
