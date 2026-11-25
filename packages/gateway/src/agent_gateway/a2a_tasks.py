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
    InternalError,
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
    WorkerUnavailable,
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
    runs: Any, identity: Identity, agent: Any, message: Message, *, wait: float,
    conversations: Any = None, before_admit: Any = None,
) -> Task:  # fmt: skip
    """SendMessage: one message, one run. To a chat agent, the message joins the caller's
    conversation for its contextId, or starts one (ADR 0020 §5). `before_admit(run_id)`:
    what to keep before the run can start (a push config sent with it, #214)."""
    if not message.message_id or len(message.message_id) > MAX_MESSAGE_ID:
        raise InvalidParamsError(message=f"messageId is required, at most {MAX_MESSAGE_ID} chars")
    if message.task_id:
        # A task this caller can't see doesn't exist for them (A2A §3.4.2, the TCK's
        # CORE-MULTI-004, #209); one they can see takes no more input.
        await _view(runs, identity, agent.agent_id, message.task_id)
        raise UnsupportedOperationError(
            message="a run takes one input: send a new message, without taskId"
        )
    data = input_of(message, (agent.spec.get("contract") or {}).get("input") or {})
    context = message.context_id or None
    if agent.spec.get("chat") and conversations is not None:
        return await _chat(runs, conversations, identity, agent, data, context, wait,
                           before_admit)  # fmt: skip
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
            before_admit=before_admit,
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


async def _chat(
    runs: Any, conversations: Any, identity: Identity, agent: Any, data: dict[str, Any],
    context: str | None, wait: float, before_admit: Any = None,
) -> Task:  # fmt: skip
    """A chat agent's message: the caller's conversation with this context (theirs alone:
    another caller's same contextId is another conversation), one run, one task."""
    import uuid

    from platform_db.conversations import ConversationBusy

    context = context or uuid.uuid4().hex  # the server mints one; the client keeps it
    try:
        conversation = await conversations.start(identity, agent.agent_id, channel="a2a",
                                                 context_id=context)  # fmt: skip
        view = await conversations.send(identity, conversation["id"], data["message"],
                                        wait=wait, also_before=before_admit)  # fmt: skip
    except Started as started:
        view = started.view | {"agent_id": agent.agent_id, "pending": []}
    except ConversationBusy as exc:
        raise _refused("conversation_busy", str(exc), retryable=True) from None
    except InputNotValid as exc:
        raise InvalidParamsError(message=str(exc), data=error_info("invalid_input", str(exc))
                                 ) from None  # fmt: skip
    except (BudgetExceeded, RateLimited, NotAuthorized, ConnectionRequired) as exc:
        code = {
            BudgetExceeded: "budget_exceeded",
            RateLimited: "rate_limited",
            NotAuthorized: "not_authorized",
            ConnectionRequired: "connection_required",
        }
        raise _refused(code[type(exc)], str(exc), retryable=isinstance(exc, RateLimited)
                       ) from None  # fmt: skip
    return await as_task(runs, identity, view | {"context_id": context})


async def task(runs: Any, identity: Identity, agent_id: str, task_id: str) -> Task:
    """GetTask: the run, if the caller may see it, through this agent's endpoint."""
    view = await _view(runs, identity, agent_id, task_id)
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


async def as_task(
    runs: Any, identity: Identity, view: dict[str, Any], *, artifacts: bool = True
) -> Task:
    """The task a run is now. `artifacts`: ListTasks leaves them out unless asked."""
    run, status = view["id"], view["status"]
    context = view.get("context_id") or run
    found: list[Artifact] = []
    metadata = struct_pb2.Struct()
    if status == "succeeded" and not artifacts:
        said = "the run succeeded"
    elif status == "succeeded":
        output = (await runs.result(identity, run)).get("output")
        found.append(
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
        artifacts=found,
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


# --- #207: cancel, list, stream ---------------------------------------------------------

TERMINAL = {"succeeded", "failed", "cancelled"}
WORKING_STATUSES = {"running", "waiting", "needs_reconciliation"}
BY_STATE = {  # ListTasks' status filter, as run statuses
    TaskState.TASK_STATE_COMPLETED: {"succeeded"},
    TaskState.TASK_STATE_FAILED: {"failed"},
    TaskState.TASK_STATE_CANCELED: {"cancelled"},
    TaskState.TASK_STATE_WORKING: WORKING_STATUSES,
}
STREAM_POLL_SECONDS = 2.0
STREAM_SECONDS = 3600.0  # a stream ends after an hour; subscribing again picks it up


async def _view(runs: Any, identity: Identity, agent_id: str, task_id: str) -> dict[str, Any]:
    """The run, if the caller may see it, through this agent's endpoint."""
    try:
        view = await runs.get(identity, task_id)
    except (ExecutionNotFound, NotAuthorized):
        raise TaskNotFoundError() from None  # someone else's: not found, as on REST
    except WorkerUnavailable as exc:  # no run worker answering yet (#230): ask again
        raise InternalError(
            message=str(exc), data=error_info("unavailable", str(exc), retryable=True)
        ) from None
    if view.get("agent_id") != agent_id:
        raise TaskNotFoundError()
    return view


async def cancel(runs: Any, identity: Identity, agent_id: str, task_id: str) -> Task:
    """CancelTask: a task still going is cancelled; one that ended can't be."""
    from a2a.utils.errors import TaskNotCancelableError

    view = await _view(runs, identity, agent_id, task_id)
    if view["status"] in TERMINAL:
        raise TaskNotCancelableError(message=f"the task already ended: {view['status']}")
    try:
        view = await runs.cancel(identity, task_id) | {"context_id": view.get("context_id")}
    except NotAuthorized:  # someone else's run: only operators cancel it
        raise TaskNotFoundError() from None
    return await as_task(runs, identity, view)


async def listing(runs: Any, identity: Identity, agent_id: str, params: Any) -> Any:
    """ListTasks: this agent's tasks the caller may see, newest first, a page at a time
    (50 by default, 100 at most). Scoped before any query, by Runs.list."""
    from a2a.types import ListTasksResponse

    size = params.page_size or 50
    if not 1 <= size <= 100:
        raise InvalidParamsError(message="pageSize is 1 to 100")
    wanted = BY_STATE.get(params.status) if params.status else None
    if params.status and wanted is None:
        raise InvalidParamsError(message=f"tasks are never {TaskState.Name(params.status)} here")
    one = next(iter(wanted)) if wanted and len(wanted) == 1 else None
    page = await runs.list(
        identity, agent_id=agent_id, status=one, limit=size, cursor=params.page_token or None
    )
    rows = [
        r
        for r in page["runs"]
        if (wanted is None or r["status"] in wanted)
        and (not params.context_id or (r.get("context_id") or r["id"]) == params.context_id)
    ]
    tasks = []
    for row in rows:
        view = {"id": row["id"], "agent_id": row["agent_id"], "status": row["status"],
                "context_id": row.get("context_id"), "pending": []}  # fmt: skip
        if row["status"] in WORKING_STATUSES:
            view = await runs.get(identity, row["id"])  # what it waits on
        task_ = await as_task(runs, identity, view, artifacts=params.include_artifacts)
        tasks.append(task_)
    return ListTasksResponse(
        tasks=tasks, next_page_token=page.get("next") or "", page_size=size, total_size=len(tasks)
    )


async def follow(runs: Any, identity: Identity, view: dict[str, Any], *, pieces: Any = None) -> Any:
    """The task, then an update each time its state changes, then its result: until it
    ends, or an hour (ADR 0016 §6). Server-side it's the run read every few seconds.
    With `pieces` (a chat reply's, §6 of ADR 0020), its text as it's written, between."""
    import asyncio
    import json
    import time

    from a2a.types import TaskArtifactUpdateEvent, TaskStatusUpdateEvent

    task_ = await as_task(runs, identity, view)
    yield task_
    last, run = (view["status"], waiting_on(view)), view["id"]
    deadline = time.monotonic() + STREAM_SECONDS
    while view["status"] not in TERMINAL and time.monotonic() < deadline:
        if pieces is None:
            await asyncio.sleep(STREAM_POLL_SECONDS)
        else:
            until = time.monotonic() + STREAM_POLL_SECONDS
            while (left := until - time.monotonic()) > 0:
                try:
                    piece = json.loads(await asyncio.wait_for(pieces.get(), timeout=left))
                except TimeoutError:
                    break
                if piece.get("run") == run and piece.get("text"):
                    yield TaskArtifactUpdateEvent(
                        task_id=run, context_id=task_.context_id, append=True, last_chunk=False,
                        artifact=Artifact(artifact_id=f"{run}:reply", name="reply",
                                          parts=[Part(text=piece["text"])]),
                    )  # fmt: skip
                if piece.get("end"):
                    break
        view = await runs.get(identity, run)
        now = (view["status"], waiting_on(view))
        if now == last:
            continue
        last = now
        task_ = await as_task(runs, identity, view)
        if task_.artifacts:
            yield TaskArtifactUpdateEvent(
                task_id=run, context_id=task_.context_id, artifact=task_.artifacts[0],
                last_chunk=True,
            )  # fmt: skip
        yield TaskStatusUpdateEvent(task_id=run, context_id=task_.context_id, status=task_.status)


async def stream(
    runs: Any, identity: Identity, agent: Any, message: Message, *, conversations: Any = None
) -> Any:
    """SendStreamingMessage: the run admitted at once, then followed. A chat agent's
    reply also comes as it's written: text appended to the `reply` artifact (ADR 0020 §6)."""
    if not (agent.spec.get("chat") and conversations is not None):
        first = await admit(runs, identity, agent, message, wait=0.0)
        async for event in follow(runs, identity, await runs.get(identity, first.id)):
            yield event
        return
    import uuid

    if not message.context_id:  # the server mints one, before listening on it
        message.context_id = uuid.uuid4().hex
    conversation = await conversations.start(identity, agent.agent_id, channel="a2a",
                                             context_id=message.context_id)  # fmt: skip
    channel = conversations.channel(identity, conversation["id"])
    queue = await conversations.streams.watch(channel)  # before the message: hear it all
    try:
        first = await admit(runs, identity, agent, message, wait=0.0,
                            conversations=conversations)  # fmt: skip
        async for event in follow(runs, identity, await runs.get(identity, first.id),
                                  pieces=queue):  # fmt: skip
            yield event
    finally:
        await conversations.streams.unwatch(channel, queue)


async def subscribe(runs: Any, identity: Identity, agent_id: str, task_id: str) -> Any:
    """SubscribeToTask: a task still going, followed; one that ended has nothing more."""
    view = await _view(runs, identity, agent_id, task_id)
    if view["status"] in TERMINAL:
        raise UnsupportedOperationError(message=f"the task already ended: {view['status']}")
    async for event in follow(runs, identity, view):
        yield event
