"""Long runs over MCP (ADR 0015 §4 and §5, #190): the run tools, and the Tasks extension.

A run's handle is its execution ID. Every use checks the caller as REST does (their own
run, or anyone's for those who may see all runs; within a key's agents), so knowing a
handle grants nothing: someone else's run is "no such run", as on REST.

Two ways to follow a run that didn't finish within the call:
- **the run tools,** for any client: `runs.get`, `runs.result`, `runs.cancel`, `runs.list`;
- **the Tasks extension** (`io.modelcontextprotocol/tasks`, 2026-07-28), for a client that
  declares it in the call: the call answers with a task, whose ID is the run's handle,
  and `tasks/get` answers with what the call would have returned once the run is done.

A run waiting for approval is a `working` task that says on whom it waits. It's never
`input_required`: that would ask the client to answer, and approving is a person's
decision in the approvals inbox, never the calling app's (ADR 0015 §5).
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import mcp_types as types
from mcp.shared.exceptions import MCPError
from pydantic import ConfigDict, Field

from agent_engine.errors import ExecutionNotFound, WorkerUnavailable

from .identity import Identity, NotAuthorized
from .mcp_calls import failure, settled, waiting_on
from .mcp_tools import CANCEL_RUN, GET_RESULT, GET_RUN, LIST_RUNS, RUN_STATUSES

TASKS = "io.modelcontextprotocol/tasks"
CLIENT_CAPABILITIES = "io.modelcontextprotocol/clientCapabilities"
POLL_MS = 5_000  # a run's steps take seconds at least; most wait on a model or a person
UNFINISHED = {"running", "waiting", "needs_reconciliation"}


# --- the run tools ----------------------------------------------------------------------


async def call_run_tool(
    runs: Any, identity: Identity, name: str, arguments: dict[str, Any] | None, *, wait: float
) -> types.CallToolResult:
    arguments = arguments or {}
    try:
        if name == LIST_RUNS:
            return await _list(runs, identity, arguments)
        run = arguments.get("run")
        if not isinstance(run, str) or not 1 <= len(run) <= 200:
            return failure("invalid_input", "`run` must be a run's handle")
        if set(arguments) - {"run"}:
            return failure("invalid_input", f"{name} takes only `run`")
        if name == GET_RUN:
            return _view_result(await runs.get(identity, run))
        if name == GET_RESULT:
            # It waits for the run, up to the call's own budget: a model can't wait between
            # checks, and would otherwise ask again at once, and again (#192, live).
            return await settled(runs, identity, await runs.wait(identity, run, wait))
        if name == CANCEL_RUN:
            return _view_result(await runs.cancel(identity, run))
    except ExecutionNotFound:
        return failure("not_found", "no such run")
    except NotAuthorized as exc:
        return failure("not_authorized", str(exc))
    except WorkerUnavailable as exc:  # no run worker answering yet (#230)
        return failure("unavailable", str(exc), retryable=True, retry_after=5, run=run)
    raise MCPError(types.INVALID_PARAMS, f"Unknown tool: {name}")


async def _list(runs: Any, identity: Identity, arguments: dict[str, Any]) -> types.CallToolResult:
    agent, status, limit = (
        arguments.get("agent"),
        arguments.get("status"),
        arguments.get("limit", 20),
    )
    if set(arguments) - {"agent", "status", "limit"}:
        return failure("invalid_input", f"{LIST_RUNS} takes `agent`, `status` and `limit`")
    if agent is not None and (not isinstance(agent, str) or not 1 <= len(agent) <= 63):
        return failure("invalid_input", "`agent` must be an agent's ID")
    if status is not None and status not in RUN_STATUSES:
        return failure("invalid_input", f"`status` must be one of {', '.join(RUN_STATUSES)}")
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 100:
        return failure("invalid_input", "`limit` must be 1 to 100")
    found = await runs.list(identity, agent_id=agent, status=status, limit=limit)
    body = {
        "runs": [
            {
                "run": r["id"],
                "agent": r["agent_id"],
                "version": r["agent_version"],
                "status": r["status"],
                "reason": r.get("reason"),
                "channel": r.get("channel"),
                "created_at": r.get("created_at"),
            }
            for r in found["runs"]
        ]
    }
    return _structured(body, f"{len(body['runs'])} runs")


def run_summary(view: dict[str, Any]) -> dict[str, Any]:
    """What a caller sees of a run: never its pending tokens or payloads."""
    summary: dict[str, Any] = {
        "run": view["id"],
        "agent": view["agent_id"],
        "version": view["agent_version"],
        "status": view["status"],
        "reason": view.get("reason"),
        "started_at": view.get("started_at"),
        "deadline_at": view.get("deadline_at"),
        "channel": view.get("channel"),
        "tokens": (view.get("usage") or {}).get("tokens"),
        "cost_credits": (view.get("usage") or {}).get("cost_credits"),
    }
    if view["status"] in UNFINISHED:
        summary["waiting_on"] = waiting_on(view)
    if view["status"] == "succeeded":
        summary["result_with"] = GET_RESULT
    return summary


def _view_result(view: dict[str, Any]) -> types.CallToolResult:
    summary = run_summary(view)
    text = f"{summary['agent']}: {summary['status']}"
    if "waiting_on" in summary:
        text += f", waiting on {summary['waiting_on']}"
    return _structured(summary, text)


def _structured(body: dict[str, Any], text: str) -> types.CallToolResult:
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=text)], structured_content=body
    )


# --- the Tasks extension ----------------------------------------------------------------


def wants_tasks(meta: dict[str, Any] | None) -> bool:
    """Whether this request's client declared the Tasks extension. A task goes only to a
    client that did (the extension's rule); everyone else gets the handle."""
    capabilities = (meta or {}).get(CLIENT_CAPABILITIES) or {}
    extensions = capabilities.get("extensions") if isinstance(capabilities, dict) else None
    return isinstance(extensions, dict) and TASKS in extensions


def unfinished(result: types.CallToolResult) -> bool:
    body = result.structured_content or {}
    return not result.is_error and body.get("status") in UNFINISHED


def created(result: types.CallToolResult, started_at: str | None = None) -> dict[str, Any]:
    """The task for a call whose run is still going."""
    body = result.structured_content or {}
    now = _now()
    return {
        "resultType": "task",
        "taskId": body["run"],
        "status": "working",
        "statusMessage": f"waiting on {body.get('waiting_on') or 'the agent to finish'}",
        "createdAt": started_at or now,
        "lastUpdatedAt": now,
        "ttlMs": None,  # a run is kept as runs are; its handle doesn't expire
        "pollIntervalMs": POLL_MS,
    }


def declared(params: Any) -> None:
    """A tasks/* request must come from a client that declares the extension in it:
    otherwise it's refused as a missing capability (the extension's rule)."""
    meta = params.meta if isinstance(params.meta, dict) else None
    if not wants_tasks(meta):
        raise MCPError(
            types.MISSING_REQUIRED_CLIENT_CAPABILITY,
            f"this request needs the {TASKS} extension in its client capabilities",
            {"requiredCapabilities": {"extensions": {TASKS: {}}}},  # what it needs, by name
        )


class TaskParams(types.RequestParams):
    model_config = ConfigDict(populate_by_name=True, extra="allow")
    task_id: str = Field(alias="taskId", min_length=1, max_length=200)


async def get_task(runs: Any, identity: Identity, task_id: str) -> dict[str, Any]:
    view = await _task_run(runs, identity, task_id)
    task: dict[str, Any] = {
        "resultType": "complete",
        "taskId": task_id,
        "createdAt": view.get("started_at") or _now(),
        "lastUpdatedAt": _now(),
        "ttlMs": None,
    }
    status = view["status"]
    if status in UNFINISHED:
        return task | {
            "status": "working",
            "statusMessage": f"waiting on {waiting_on(view)}",
            "pollIntervalMs": POLL_MS,
        }
    if status == "cancelled":
        return task | {"status": "cancelled", "statusMessage": "the run was cancelled"}
    # Done: what the call would have returned. A failed run is the call's own error
    # result, as it would have been had it failed within the call: the task completed.
    answer = await settled(runs, identity, view)
    return task | {
        "status": "completed",
        "statusMessage": "the run failed" if answer.is_error else "the run succeeded",
        "result": answer.model_dump(by_alias=True, exclude_none=True, mode="json"),
    }


async def cancel_task(runs: Any, identity: Identity, task_id: str) -> dict[str, Any]:
    """Cooperative, as the extension says: a run that already ended stays as it ended."""
    await _task_run(runs, identity, task_id)
    try:
        await runs.cancel(identity, task_id)
    except NotAuthorized as exc:
        raise MCPError(types.INVALID_PARAMS, str(exc)) from None
    return {"resultType": "complete"}


def update_task() -> dict[str, Any]:
    """A run never asks the client for input (approvals are a person's, in the inbox), so
    there's never an outstanding request: responses are ignored, as the extension says
    responses to unknown keys are."""
    return {"resultType": "complete"}


async def _task_run(runs: Any, identity: Identity, task_id: str) -> dict[str, Any]:
    try:
        return await runs.get(identity, task_id)
    except (ExecutionNotFound, NotAuthorized):
        raise MCPError(types.INVALID_PARAMS, f"Unknown task: {task_id}") from None
    except WorkerUnavailable as exc:  # no run worker answering yet (#230)
        raise MCPError(types.INTERNAL_ERROR, str(exc)) from None


def _now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")
