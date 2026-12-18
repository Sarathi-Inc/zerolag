"""An AI employee as an A2A agent: JSON-RPC at `/employees/<slug>/a2a` (A2A 1.0, and 0.3 on
the same address) and its public card at `/employees/<slug>/.well-known/agent-card.json`.

One handler serves every employee: `KeyGuard` in front of the RPC route finds the employee
and key (or use token) from the slug and the bearer, and each call reads that caller from its call
context (put there by `_ContextBuilder`, from the guarded request's scope). A message is a
task, through the same intake as REST; it is returned at once. Refusals inside a call are
A2A errors with REST's sentences: an unknown task (or another key's) is `TaskNotFoundError`,
other refusals `InvalidParamsError`.

Status mapping: queued -> submitted, running -> working, waiting -> input-required (the first
pending approval's title in the message), succeeded -> completed (the result text as one text
artifact), failed/stopped/expired -> failed, cancelled -> canceled; an ended task's error
sentence is its status message.

Not offered: live updates (streaming, subscribe) and webhooks set after the task is sent. A
webhook is `configuration.task_push_notification_config.url` at send (REST's checks); its
`token` isn't used (deliveries are signed) and is never stored or echoed.

The card shows the employee's name, its first goal and one skill; never its tools, apps,
routines, knowledge bases or owner.
"""

import logging
from collections.abc import AsyncGenerator, Awaitable, MutableMapping
from typing import Any

from a2a.helpers.proto_helpers import get_message_text, new_text_artifact, new_text_message
from a2a.server.context import ServerCallContext
from a2a.server.events.event_queue import Event
from a2a.server.request_handlers import RequestHandler
from a2a.server.request_handlers.response_helpers import agent_card_to_dict
from a2a.server.routes import create_jsonrpc_routes
from a2a.server.routes.common import DefaultServerCallContextBuilder
from a2a.types import (
    AgentCapabilities,
    AgentCard,
    AgentInterface,
    AgentSkill,
    HTTPAuthSecurityScheme,
    SecurityRequirement,
    SecurityScheme,
    StringList,
)
from a2a.types.a2a_pb2 import (
    CancelTaskRequest,
    DeleteTaskPushNotificationConfigRequest,
    GetExtendedAgentCardRequest,
    GetTaskPushNotificationConfigRequest,
    GetTaskRequest,
    ListTaskPushNotificationConfigsRequest,
    ListTaskPushNotificationConfigsResponse,
    ListTasksRequest,
    ListTasksResponse,
    Message,
    SendMessageRequest,
    SubscribeToTaskRequest,
    TaskPushNotificationConfig,
    TaskState,
    TaskStatus,
)
from a2a.types.a2a_pb2 import Task as A2ATask
from a2a.utils.errors import (
    A2AError,
    ExtendedAgentCardNotConfiguredError,
    InternalError,
    InvalidParamsError,
    TaskNotFoundError,
    UnsupportedOperationError,
)
from fastapi import FastAPI
from google.protobuf import json_format
from sqlalchemy import select
from starlette.requests import Request
from starlette.routing import Route

from zerolag.employees.identity import NotAnEmployee, load_plan
from zerolag.employees.models import Employee
from zerolag.outside import intake, routes
from zerolag.outside import tasks as ot
from zerolag.outside.guard import STATE_KEY, Caller, KeyGuard, caller, caller_from_scope
from zerolag.outside.keys import NOT_FOUND, OutsideRefused
from zerolag.outside.models import EmployeeTask

log = logging.getLogger(__name__)

RPC_PATH = "/employees/{slug}/a2a"
CARD_PATH = "/employees/{slug}/.well-known/agent-card.json"
MAX_DESCRIPTION = 200
DEFAULT_PAGE = 20
MAX_PAGE = 100

UNEXPECTED = "Something went wrong. Try again."
MORE_INPUT = "A task from outside can't take more input. Start a new task."
NO_LIVE = "Live updates aren't available; use tasks/get or a webhook."
WEBHOOKS_AT_SEND = "Webhooks are set when the task is sent."
NO_WEBHOOK = "This task has no webhook."
NO_EXTENDED_CARD = "This AI employee has no extended card."
BAD_PAGE_SIZE = "The page size must be a whole number from 1 to 100."
ONLY_POST = "Only POST is allowed here."
WAITING = "Waiting for the owner's approval."
WAITING_FOR = "Waiting for the owner's approval: {title}."
SKILL_DESCRIPTION = (
    "Hand this AI employee a task in plain words, with optional data as a JSON object. "
    "Actions that change things wait for its owner's approval."
)

STATES = {
    "queued": TaskState.TASK_STATE_SUBMITTED,
    "running": TaskState.TASK_STATE_WORKING,
    "waiting": TaskState.TASK_STATE_INPUT_REQUIRED,
    "succeeded": TaskState.TASK_STATE_COMPLETED,
    "failed": TaskState.TASK_STATE_FAILED,
    "stopped": TaskState.TASK_STATE_FAILED,
    "expired": TaskState.TASK_STATE_FAILED,
    "cancelled": TaskState.TASK_STATE_CANCELED,
}


# --- the mapping -----------------------------------------------------------------------------


def _agent_message(task_id: str, text: str) -> Message:
    return new_text_message(text, context_id=task_id, task_id=task_id)


def _status_text(view: dict) -> str | None:
    if view["status"] == "waiting":
        pending = [a for a in view.get("approvals") or [] if a.get("decision") == "pending"]
        return WAITING_FOR.format(title=pending[0]["title"]) if pending else WAITING
    if view["status"] in ot.ENDED:  # failed, stopped, expired; a cancellation's reason too
        return view.get("error") or None
    return None


def a2a_task(view: dict) -> A2ATask:
    """An outside task's view (`tasks.view`) as an A2A task; its id is also its context."""
    task_id = view["id"]
    status = TaskStatus(state=STATES[view["status"]])
    text = _status_text(view)
    if text:
        status.message.CopyFrom(_agent_message(task_id, text))
    out = A2ATask(id=task_id, context_id=task_id, status=status)
    result = view.get("result") or {}
    if view["status"] == "succeeded" and isinstance(result.get("text"), str):
        out.artifacts.append(
            new_text_artifact("result", result["text"], artifact_id=f"{task_id}-result")
        )
    return out


def _whole(value: Any) -> Any:
    """A data part's JSON with whole-number floats back as ints: protobuf's `Value` holds every
    number as a double, so `{"n": 1}` arrives as `{"n": 1.0}`. Integers beyond 2**53 have
    already lost precision by then."""
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, dict):
        return {name: _whole(item) for name, item in value.items()}
    if isinstance(value, list):
        return [_whole(item) for item in value]
    return value


def _error(exc: OutsideRefused) -> A2AError:
    if exc.status == 404:
        return TaskNotFoundError(exc.sentence)
    if exc.status >= 500:
        return InternalError(UNEXPECTED)
    return InvalidParamsError(exc.sentence)


# --- the handler -----------------------------------------------------------------------------


class _ContextBuilder(DefaultServerCallContextBuilder):
    """The SDK's context (the headers it reads the A2A version from), less the key, plus the
    caller the guard found for this request."""

    def build(self, request: Request) -> ServerCallContext:
        context = super().build(request)
        context.state["headers"] = {
            name: value
            for name, value in context.state.get("headers", {}).items()
            if name.lower() != "authorization"
        }
        context.state[STATE_KEY] = caller_from_scope(request.scope)
        return context


class EmployeeTaskHandler(RequestHandler):
    def __init__(self, app: FastAPI) -> None:
        self.app = app

    @staticmethod
    def _caller(context: ServerCallContext | None) -> Caller:
        found = (context.state if context is not None else {}).get(STATE_KEY)
        return found if found is not None else caller()

    async def _run[T](
        self,
        call: Awaitable[T],
        context: ServerCallContext | None = None,
        name: str | None = None,
    ) -> T:
        """The call, its refusals as A2A errors. With `name`, a use token's call is recorded
        in its audit log under that (`/mcp`'s) name before the answer."""
        status = 500
        try:
            answer = await call
            status = 200
            return answer
        except OutsideRefused as exc:
            status = exc.status
            raise _error(exc) from None
        except A2AError:
            status = 400
            raise
        except Exception as exc:  # noqa: BLE001  (its type only: a message may hold data)
            log.error("an A2A call failed: %s", type(exc).__name__)
            raise InternalError(UNEXPECTED) from None
        finally:
            if name is not None:
                who = self._caller(context)
                await routes.audited(self.app, who.key, name, who.employee, status)

    async def _view(self, task: EmployeeTask) -> A2ATask:
        return a2a_task(await ot.view(self.app, task))

    async def _own(self, context: ServerCallContext, task_id: str) -> EmployeeTask:
        return await intake.own_task(self.app, self._caller(context).key, task_id)

    async def on_message_send(
        self, params: SendMessageRequest, context: ServerCallContext
    ) -> A2ATask | Message:
        """Creates the task and returns it at once; never waits for the result."""

        async def send() -> A2ATask:
            message = params.message
            if message.task_id:
                raise InvalidParamsError(MORE_INPUT)
            idem = message.message_id or None
            if idem is not None and len(idem) > routes.MAX_IDEMPOTENCY_KEY:
                raise InvalidParamsError(routes.BAD_IDEMPOTENCY_KEY)
            body: dict[str, Any] = {"input": get_message_text(message)}
            for part in message.parts:
                if part.WhichOneof("content") == "data":
                    body["data"] = _whole(json_format.MessageToDict(part.data))
                    break
            url = params.configuration.task_push_notification_config.url
            if url:
                body["webhook_url"] = url
            who = self._caller(context)
            task = await intake.start(self.app, who.employee, who.key, body, idem)
            return await self._view(task)

        return await self._run(send(), context, "ask_employee")

    async def on_get_task(self, params: GetTaskRequest, context: ServerCallContext) -> A2ATask:
        async def get() -> A2ATask:
            return await self._view(await self._own(context, params.id))

        return await self._run(get(), context, "get_task")

    async def on_cancel_task(
        self, params: CancelTaskRequest, context: ServerCallContext
    ) -> A2ATask:
        """Idempotent: an ended task is returned as it is."""

        async def cancel() -> A2ATask:
            task = await self._own(context, params.id)
            return await self._view(await ot.cancel(self.app, task))

        return await self._run(cancel(), context, "cancel_task")

    async def on_list_tasks(
        self, params: ListTasksRequest, context: ServerCallContext
    ) -> ListTasksResponse:
        """This key's tasks, newest first; `page_token` is REST's cursor. A `context_id` is a
        task id (each task is its own context): the list is that task, if it is this key's.
        Artifacts only with `include_artifacts`. `status_timestamp_after` is ignored: a task
        keeps no time of its last status change."""
        size = params.page_size or DEFAULT_PAGE
        if not 1 <= size <= MAX_PAGE:
            raise InvalidParamsError(BAD_PAGE_SIZE)
        # A2A's failed is ours failed, stopped and expired
        # no status asked for: no filter; a state we never produce: an empty page
        statuses: list[str] | None = None
        if params.status != TaskState.TASK_STATE_UNSPECIFIED:
            statuses = [ours for ours, theirs in STATES.items() if theirs == params.status]

        async def page() -> ListTasksResponse:
            if statuses == []:
                return ListTasksResponse(tasks=[], next_page_token="", page_size=size)
            key = self._caller(context).key
            nxt: str | None = None
            if params.context_id:
                try:
                    tasks = [await intake.own_task(self.app, key, params.context_id)]
                except OutsideRefused as exc:
                    if exc.status != 404:
                        raise
                    tasks = []
                tasks = [t for t in tasks if statuses is None or t.status in statuses]
            else:
                tasks, nxt = await routes.page_tasks(
                    self.app, key, statuses, size, params.page_token or None
                )
            views = [await self._view(t) for t in tasks]
            if not params.include_artifacts:
                for view in views:
                    del view.artifacts[:]
            return ListTasksResponse(tasks=views, next_page_token=nxt or "", page_size=size)

        return await self._run(page(), context, "list_tasks")

    async def on_message_send_stream(
        self, params: SendMessageRequest, context: ServerCallContext
    ) -> AsyncGenerator[Event]:
        raise UnsupportedOperationError(NO_LIVE)
        yield  # an async generator, as the SDK expects  # pragma: no cover

    async def on_subscribe_to_task(
        self, params: SubscribeToTaskRequest, context: ServerCallContext
    ) -> AsyncGenerator[Event]:
        raise UnsupportedOperationError(NO_LIVE)
        yield  # pragma: no cover

    # ---- push notifications: only the webhook given at send

    @staticmethod
    def _config(task: EmployeeTask) -> TaskPushNotificationConfig:
        return TaskPushNotificationConfig(id=task.id, task_id=task.id, url=task.webhook_url or "")

    async def on_get_task_push_notification_config(
        self, params: GetTaskPushNotificationConfigRequest, context: ServerCallContext
    ) -> TaskPushNotificationConfig:
        async def get() -> TaskPushNotificationConfig:
            task = await self._own(context, params.task_id)
            if not task.webhook_url:
                raise InvalidParamsError(NO_WEBHOOK)
            return self._config(task)

        return await self._run(get())

    async def on_list_task_push_notification_configs(
        self, params: ListTaskPushNotificationConfigsRequest, context: ServerCallContext
    ) -> ListTaskPushNotificationConfigsResponse:
        async def listed() -> ListTaskPushNotificationConfigsResponse:
            task = await self._own(context, params.task_id)
            configs = [self._config(task)] if task.webhook_url else []
            return ListTaskPushNotificationConfigsResponse(configs=configs)

        return await self._run(listed())

    async def on_create_task_push_notification_config(
        self, params: TaskPushNotificationConfig, context: ServerCallContext
    ) -> TaskPushNotificationConfig:
        raise UnsupportedOperationError(WEBHOOKS_AT_SEND)

    async def on_delete_task_push_notification_config(
        self, params: DeleteTaskPushNotificationConfigRequest, context: ServerCallContext
    ) -> None:
        raise UnsupportedOperationError(WEBHOOKS_AT_SEND)

    async def on_get_extended_agent_card(
        self, params: GetExtendedAgentCardRequest, context: ServerCallContext
    ) -> AgentCard:
        raise ExtendedAgentCardNotConfiguredError(NO_EXTENDED_CARD)


# --- the card --------------------------------------------------------------------------------


def agent_card(name: str, description: str, version: int, url: str) -> AgentCard:
    return AgentCard(
        name=name,
        description=description[:MAX_DESCRIPTION],
        version=str(version),
        supported_interfaces=[
            AgentInterface(url=url, protocol_binding="JSONRPC", protocol_version="1.0"),
            AgentInterface(url=url, protocol_binding="JSONRPC", protocol_version="0.3"),
        ],
        capabilities=AgentCapabilities(streaming=False, push_notifications=False),
        default_input_modes=["text/plain", "application/json"],
        default_output_modes=["text/plain"],
        skills=[
            AgentSkill(
                id="task",
                name="Hand it a task",
                description=SKILL_DESCRIPTION,
                tags=["task"],
                input_modes=["text/plain", "application/json"],
            )
        ],
        security_schemes={
            "bearer": SecurityScheme(
                http_auth_security_scheme=HTTPAuthSecurityScheme(scheme="bearer")
            )
        },
        security_requirements=[SecurityRequirement(schemes={"bearer": StringList()})],
    )


async def _card(scope: MutableMapping[str, Any], receive, send) -> None:
    """Behind `KeyGuard(require_key=False)`: the employee exists with outside access on."""
    request = Request(scope, receive)
    app = request.app
    slug = request.path_params["slug"]
    async with app.state.sessionmaker() as db:
        employee = await db.scalar(
            select(Employee).where(Employee.slug == slug, Employee.outside_enabled.is_(True))
        )
        try:
            if employee is None:  # turned off since the guard looked
                raise NotAnEmployee(NOT_FOUND)
            plan = await load_plan(db, employee.project_id, employee.prd_version)
        except NotAnEmployee:
            await routes._error(404, NOT_FOUND)(scope, receive, send)
            return
    base = app.state.settings.public_base_url.rstrip("/")
    url = base + RPC_PATH.format(slug=slug)
    card = agent_card(plan.role.name, plan.role.goals[0], employee.prd_version, url)
    await routes._json(agent_card_to_dict(card))(scope, receive, send)


# --- the routes ------------------------------------------------------------------------------


def _post_only(inner):
    """The SDK's endpoint answers POST; anything else (past the guard) is REST's 405."""

    async def app(scope: MutableMapping[str, Any], receive, send) -> None:
        if scope.get("method") != "POST":
            answer = routes._error(405, ONLY_POST)
            answer.headers["allow"] = "POST"
            await answer(scope, receive, send)
            return
        await inner(scope, receive, send)

    return app


def build(app: FastAPI) -> list[Route]:
    """The card and RPC routes, to register before REST's catch-all. Each has the guard as its
    endpoint and no method list, so every request meets the guard first."""
    handler = EmployeeTaskHandler(app)
    (sdk,) = create_jsonrpc_routes(
        handler, RPC_PATH, context_builder=_ContextBuilder(), enable_v0_3_compat=True
    )
    return [
        Route(CARD_PATH, endpoint=KeyGuard(_card, require_key=False)),
        Route(RPC_PATH, endpoint=KeyGuard(_post_only(sdk.app))),
    ]
