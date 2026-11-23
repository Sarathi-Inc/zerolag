"""A2A messages and tasks over the gateway's runs (ADR 0016 §4, §5, §7; #206).

A message starts a run, admitted exactly as REST's create_run: the same validation,
release, bindings, budget and limits. The task *is* the run: its ID is the run's
handle. Its state is the run's, mapped as the ADR's table says. A run waiting for a
person is WORKING, never INPUT_REQUIRED, because only a person approves, in the inbox.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from a2a.types import Artifact, Message, Part, Role, Task, TaskState, TaskStatus
from a2a.utils.errors import (
    ContentTypeNotSupportedError,
    InvalidParamsError,
    InvalidRequestError,
    TaskNotFoundError,
    UnsupportedOperationError,
)
from google.protobuf import json_format, struct_pb2

from agent_engine.errors import (
    ConnectionRequired,
    ExecutionNotFound,
    InputNotValid,
    SpecNotValid,
)
from platform_db.limits import RateLimited

from .identity import Identity, NotAuthorized
from .mcp_calls import waiting_on
from .registry import AgentNotFound
from .runs import BudgetExceeded, Started

MAX_MESSAGE_ID = 150  # with its prefix, inside the runs index's 200
STATES = {
    "running": TaskState.TASK_STATE_WORKING,
    "waiting": TaskState.TASK_STATE_WORKING,  # on a person: never INPUT_REQUIRED (§5)
    "needs_reconciliation": TaskState.TASK_STATE_WORKING,
    "succeeded": TaskState.TASK_STATE_COMPLETED,
    "failed": TaskState.TASK_STATE_FAILED,
    "cancelled": TaskState.TASK_STATE_CANCELED,
}


async def admit(
    runs: Any, identity: Identity, agent: Any, message: Message, *, wait: float
) -> Task:
    """SendMessage: one message, one run."""
    if not message.message_id or len(message.message_id) > MAX_MESSAGE_ID:
        raise InvalidParamsError(message=f"messageId is required, at most {MAX_MESSAGE_ID} chars")
    if message.task_id:
        raise UnsupportedOperationError(
            message="a run takes one input: send a new message, without taskId"
        )
    data = input_of(message, (agent.spec.get("contract") or {}).get("input") or {})
    context = message.context_id or None
    try:
        view = await runs.create(
            identity,
            agent.agent_id,
            data,
            # A2A makes the client choose one, unique per message: a retried message
            # joins its run; one caller's never joins another's (Runs scopes it).
            idempotency_key=f"a2a:{message.message_id}",
            wait=wait,
            channel="a2a",
            context_id=context,
        )
    except Started as started:
        view = started.view | {"agent_id": agent.agent_id, "pending": []}
    except InputNotValid as exc:
        raise InvalidParamsError(
            message=str(exc), data=error_info("invalid_input", str(exc))
        ) from None
    except AgentNotFound:
        raise TaskNotFoundError(message="no such agent") from None
    except ConnectionRequired as exc:
        raise _refused("connection_required", str(exc)) from None
    except BudgetExceeded as exc:
        raise _refused("budget_exceeded", str(exc)) from None
    except RateLimited as exc:
        raise _refused(
            "rate_limited",
            str(exc),
            retryable=True,
            retry_after_seconds=max(1, round(exc.retry_after)),
        ) from None
    except NotAuthorized as exc:
        raise _refused("not_authorized", str(exc)) from None
    except SpecNotValid:
        raise _refused("internal_error", "this agent can't run right now", retryable=True) from None
    return await as_task(runs, identity, view)


async def task(runs: Any, identity: Identity, agent_id: str, task_id: str) -> Task:
    """GetTask: the run, if the caller may see it, through this agent's endpoint."""
    try:
        view = await runs.get(identity, task_id)
    except (ExecutionNotFound, NotAuthorized):
        raise TaskNotFoundError() from None  # someone else's: not found, as on REST
    if view.get("agent_id") != agent_id:  # another agent's run, asked of this one
        raise TaskNotFoundError()
    return await as_task(runs, identity, view)


def input_of(message: Message, schema: dict[str, Any]) -> dict[str, Any]:
    """One data part is the input; or one text part, when the input is one string."""
    from .a2a import text_field

    if len(message.parts) != 1:
        raise ContentTypeNotSupportedError(
            message="send one part: a data part with the agent's input, or one text part"
        )
    part = message.parts[0]
    kind = part.WhichOneof("content")
    if kind == "data":
        value = json_format.MessageToDict(part.data)
        if not isinstance(value, dict):
            raise ContentTypeNotSupportedError(message="the data part must be a JSON object")
        return value
    field = text_field(schema)
    if kind == "text" and field is not None:
        return {field: part.text}
    raise ContentTypeNotSupportedError(
        message="this agent takes JSON: one data part matching its input schema "
        "(the card's io.sarathi/input-schema extension)"
    )


async def as_task(runs: Any, identity: Identity, view: dict[str, Any]) -> Task:
    """The task a run is now."""
    run, status = view["id"], view["status"]
    context = view.get("context_id") or run
    artifacts: list[Artifact] = []
    metadata = struct_pb2.Struct()
    if status == "succeeded":
        output = (await runs.result(identity, run)).get("output")
        artifacts.append(
            Artifact(
                artifact_id=f"{run}:result",
                name=view.get("agent_id") or "result",
                parts=[Part(data=_value(output), media_type="application/json")],
            )
        )
        said = "the run succeeded"
    elif status in ("failed", "cancelled"):
        result = await runs.result(identity, run)
        error = result.get("error") or {}
        reason = result.get("reason") or status
        said = error.get("message") or f"the run {status}"
        metadata.update({"error": canonical(reason, said)})
    else:
        said = f"waiting on {waiting_on(view | {'status': status})}"
    return Task(
        id=run,
        context_id=context,
        status=TaskStatus(
            state=STATES.get(status, TaskState.TASK_STATE_WORKING),
            message=Message(
                message_id=f"{run}:{status}",
                role=Role.ROLE_AGENT,
                parts=[Part(text=said)],
                task_id=run,
                context_id=context,
            ),
            timestamp=_now(),
        ),
        artifacts=artifacts,
        metadata=metadata,
    )


def canonical(code: str, message: str, **more: Any) -> dict[str, Any]:
    """The canonical error, as REST gives it."""
    return {"code": code, "message": message, "retryable": more.pop("retryable", False), **more}


def error_info(code: str, message: str, **more: Any) -> dict[str, str]:
    """The canonical error as a google.rpc.ErrorInfo's metadata, which A2A 1.0 errors
    carry in `data` (the SDK makes it the first detail): strings only, as ErrorInfo's
    map<string, string> says."""
    info = canonical(code, message, **more)
    return {k: str(v).lower() if isinstance(v, bool) else str(v) for k, v in info.items()}


def _refused(code: str, message: str, **more: Any) -> InvalidRequestError:
    """An admission refusal: no task is made. The SDK maps errors by their exact class,
    so it's InvalidRequest, with the canonical error in data."""
    return InvalidRequestError(message=message, data=error_info(code, message, **more))


def _value(obj: Any) -> struct_pb2.Value:
    return json_format.ParseDict(obj, struct_pb2.Value())


def _now() -> Any:
    from google.protobuf import timestamp_pb2

    stamp = timestamp_pb2.Timestamp()
    stamp.FromDatetime(datetime.now(UTC))
    return stamp
