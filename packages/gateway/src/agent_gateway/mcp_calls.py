"""Calling an agent over MCP (ADR 0015 §4 and §6, #189).

A call admits a run exactly as REST's create_run does: the same validation, version
choice, bindings, budget and limits. It waits up to the synchronous budget, then
answers with the run as it stands.

Every answer that isn't an error has the same shape, the tool's declared output schema,
so it always validates (a client rejects a result that doesn't match):

    {"run": "<handle>", "status": "succeeded", "output": {... the agent's result ...}}
    {"run": "<handle>", "status": "waiting", "waiting_on": "a support_lead to approve ...",
     "check_with": "runs.result"}

A failed or cancelled run, and anything that stopped the call, is an error result
(`isError`) carrying the canonical error, which a model can read and act on. Only what
isn't about this call (an unknown tool) is a JSON-RPC error.
"""

from __future__ import annotations

import json
from typing import Any

import mcp_types as types
from mcp.shared.exceptions import MCPError

from agent_engine.errors import ConnectionRequired, InputNotValid, SpecNotValid
from platform_db.limits import RateLimited

from .identity import Identity, NotAuthorized
from .mcp_tools import GET_RESULT, GET_RUN
from .registry import AgentNotFound
from .runs import BudgetExceeded, Started

IDEMPOTENCY_KEY = "io.sarathi/idempotency-key"  # in a call's _meta (ADR 0015 §4, amended)
MAX_KEY = 200


async def call_agent(
    runs: Any,
    identity: Identity,
    name: str,
    arguments: dict[str, Any] | None,
    meta: dict[str, Any] | None,
    *,
    wait: float,
    conversations: Any = None,
) -> types.CallToolResult:
    if identity.agents is not None and name not in identity.agents:
        raise unknown_tool(name)  # not offered to this caller, so not there at all
    key = idempotency_key(meta)
    if conversations is not None and await _is_chat(runs, identity, name):
        return await _chat(runs, conversations, identity, name, dict(arguments or {}), wait)
    try:
        view = await runs.create(
            identity, name, arguments or {}, idempotency_key=key, wait=wait, channel="mcp"
        )
    except AgentNotFound:
        raise unknown_tool(name) from None
    except Started as started:
        return envelope(started.view["id"], "running", waiting_on="the agent to finish")
    except InputNotValid as exc:
        return failure("invalid_input", str(exc))
    except ConnectionRequired as exc:
        return failure("connection_required", str(exc))
    except BudgetExceeded as exc:
        return failure("budget_exceeded", str(exc))
    except RateLimited as exc:
        return failure(
            "rate_limited", str(exc), retryable=True, retry_after=max(1, round(exc.retry_after))
        )
    except NotAuthorized as exc:
        return failure("not_authorized", str(exc))
    except SpecNotValid:
        return failure("internal_error", "this agent can't run right now", retryable=True)
    return await settled(runs, identity, view)


async def _is_chat(runs: Any, identity: Identity, name: str) -> bool:
    try:
        version = await runs.registry.choose(identity, name)
        agent = await runs.registry.get(identity, name, version)
    except AgentNotFound:
        raise unknown_tool(name) from None
    return bool(agent.spec.get("chat"))


async def _chat(
    runs: Any, conversations: Any, identity: Identity, name: str, arguments: dict[str, Any],
    wait: float,
) -> types.CallToolResult:  # fmt: skip
    """A chat agent's call (ADR 0020 §5): the conversation it names, or a new one."""
    from platform_db.conversations import ConversationBusy

    from .conversations import ConversationNotFound

    given = arguments.pop("conversation", None)
    message = arguments.get("message")
    if not isinstance(message, str) or not message:
        return failure("invalid_input", "a chat agent takes `message`, a string")
    try:
        cid = given or (await conversations.start(identity, name, channel="mcp"))["id"]
        view = await conversations.send(identity, cid, message, wait=wait)
    except Started as started:
        return envelope(started.view["id"], "running", waiting_on="the agent to finish",
                        conversation=given or started.view.get("conversation") or cid)  # fmt: skip
    except ConversationNotFound:
        return failure("not_found", f"no conversation {given}: leave it out to start one")
    except ConversationBusy as exc:
        return failure("conversation_busy", str(exc), retryable=True, run=exc.run_id)
    except InputNotValid as exc:
        return failure("invalid_input", str(exc))
    except BudgetExceeded as exc:
        return failure("budget_exceeded", str(exc))
    except RateLimited as exc:
        return failure("rate_limited", str(exc), retryable=True,
                       retry_after=max(1, round(exc.retry_after)))  # fmt: skip
    except NotAuthorized as exc:
        return failure("not_authorized", str(exc))
    return await settled(runs, identity, view, conversation=cid)


async def settled(
    runs: Any, identity: Identity, view: dict[str, Any], *, conversation: str | None = None
) -> types.CallToolResult:
    """The answer for a run as it stands."""
    run, status = view["id"], view["status"]
    if status == "succeeded":
        result = await runs.result(identity, run)
        return envelope(run, status, output=result.get("output"), conversation=conversation)
    if status in ("failed", "cancelled"):
        result = await runs.result(identity, run)
        error = result.get("error") or {}
        reason = result.get("reason") or status
        message = error.get("message") or f"the run {status}"
        return failure(reason, message, run=run, status=status)
    return envelope(run, status, waiting_on=waiting_on(view), conversation=conversation)


def waiting_on(view: dict[str, Any]) -> str:
    if view["status"] == "needs_reconciliation":
        return "an operator to reconcile an action whose outcome is unknown"
    parts = []
    for pending in view.get("pending") or ():
        if pending.get("kind") == "approval":
            roles = " or ".join(pending.get("approver_roles") or ()) or "an approver"
            parts.append(f"a {roles} to approve it in the approvals inbox")
        else:
            parts.append(f"the signal {pending.get('signal')}")
    return "; ".join(parts) or "the agent to finish"


def envelope(
    run: str,
    status: str,
    *,
    output: Any = None,
    waiting_on: str | None = None,
    conversation: str | None = None,  # a chat agent's, to pass back (ADR 0020 §5)
) -> types.CallToolResult:
    body: dict[str, Any] = {"run": run, "status": status}
    if conversation is not None:
        body["conversation"] = conversation
    if status == "succeeded":
        body["output"] = output
    else:
        body["waiting_on"] = waiting_on or "the agent to finish"
        body["check_with"] = GET_RESULT  # it waits for the run, so asking again is fine
    text = json.dumps(body, ensure_ascii=False)
    if status != "succeeded":
        text += (
            f"\n\nGet its result with {GET_RESULT}: it waits for the run, up to a while, "
            f"so call it again until the run is done. {GET_RUN} shows the status at once."
        )
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=text)], structured_content=body
    )


def failure(
    code: str,
    message: str,
    *,
    retryable: bool = False,
    retry_after: int | None = None,
    run: str | None = None,
    status: str | None = None,
) -> types.CallToolResult:
    """An error result, with the canonical error as REST gives it."""
    error: dict[str, Any] = {"code": code, "message": message, "retryable": retryable}
    if retry_after is not None:
        error["retry_after_seconds"] = retry_after
    body: dict[str, Any] = {"error": error}
    if run is not None:
        body |= {"run": run, "status": status}
    text = f"{code}: {message}"
    if retry_after is not None:
        text += f" (retry in {retry_after}s)"
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=text)],
        structured_content=body,
        is_error=True,
    )


def idempotency_key(meta: dict[str, Any] | None) -> str | None:
    """The client's own key, if it sent one. Never one we derive: a run's ID comes from
    its key for good, and clients restart request IDs, so a derived key could hand a new
    call someone's earlier run (ADR 0015 §4, amended in #189)."""
    key = (meta or {}).get(IDEMPOTENCY_KEY)
    if key is None:
        return None
    if not isinstance(key, str) or not 1 <= len(key) <= MAX_KEY:
        raise MCPError(
            types.INVALID_PARAMS, f"_meta['{IDEMPOTENCY_KEY}'] must be 1 to {MAX_KEY} characters"
        )
    return key


def unknown_tool(name: str) -> MCPError:
    return MCPError(types.INVALID_PARAMS, f"Unknown tool: {name}")
