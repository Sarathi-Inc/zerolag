"""The A2A surface of a task agent inside Zerolag: a port of the task template's `a2a.py`. The
agent card at `/.well-known/agent-card.json` (public) and JSON-RPC at `/a2a`, built on the
`a2a-sdk` server routes with our own request handler.

A message is a task, through `service` (the REST API's rules). `message/send` returns at once
with the task (`submitted` while queued, `working` once it runs); `tasks/get` and
`message/stream` read the task's rows and events, so nothing is kept in memory and a task
survives restarts. A text part is the `input` (research); a data part `{items}` is a batch,
and its text part the `instruction`. Terminal states carry the result as an artifact: text
for a text result, a data part for JSON and batch results.

Status mapping: queued -> submitted, running -> working, succeeded -> completed,
failed/stopped/interrupted -> failed (the sentence as the status message), cancelled ->
canceled.

Push notifications: the config's `url` becomes the task's `webhook_url` (same checks as
REST). Our webhooks are signed Standard Webhooks, verified with the agent's webhook secret,
so the config's `token` isn't used: it is not stored and not echoed back.

Differences from the SDK's default handler: `tasks/cancel` is idempotent (an ended task is
returned as it is, not an error), and one config per task (its id is the task id).
"""

import logging
from collections.abc import AsyncGenerator
from typing import Any

from a2a.helpers.proto_helpers import (
    get_message_text,
    new_data_artifact,
    new_text_artifact,
    new_text_message,
)
from a2a.server.context import ServerCallContext
from a2a.server.events.event_queue import Event
from a2a.server.request_handlers import RequestHandler
from a2a.server.request_handlers.response_helpers import agent_card_to_dict
from a2a.server.routes import create_jsonrpc_routes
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
    Artifact,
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
    Role,
    SendMessageRequest,
    SubscribeToTaskRequest,
    TaskArtifactUpdateEvent,
    TaskPushNotificationConfig,
    TaskState,
    TaskStatus,
    TaskStatusUpdateEvent,
)
from a2a.types.a2a_pb2 import Task as A2ATask
from a2a.utils.errors import (
    A2AError,
    ExtendedAgentCardNotConfiguredError,
    InternalError,
    InvalidParamsError,
    TaskNotFoundError,
)
from fastapi import Request
from fastapi.responses import JSONResponse
from google.protobuf import json_format
from starlette.routing import BaseRoute, Route

from zerolag.agents.config import AgentConfig
from zerolag.agents.task import messages, service
from zerolag.agents.task.service import TaskAgent, TaskError
from zerolag.agents.task.settings import spec_of
from zerolag.agents.task.store import TERMINAL, Task

log = logging.getLogger("zerolag.agents.task.a2a")

CARD_PATH = "/.well-known/agent-card.json"
RPC_PATH = "/a2a"
STATES = {
    "queued": TaskState.TASK_STATE_SUBMITTED,
    "running": TaskState.TASK_STATE_WORKING,
    "succeeded": TaskState.TASK_STATE_COMPLETED,
    "failed": TaskState.TASK_STATE_FAILED,
    "stopped": TaskState.TASK_STATE_FAILED,
    "interrupted": TaskState.TASK_STATE_FAILED,
    "cancelled": TaskState.TASK_STATE_CANCELED,
}
FAILED_TEXT = {"failed", "stopped", "interrupted", "cancelled"}  # the sentence is the message


def _error(e: TaskError) -> A2AError:
    if e.status == 404:
        return TaskNotFoundError(e.message)
    if e.status >= 500:
        return InternalError(e.message)
    return InvalidParamsError(e.message)


def _status(task: Task) -> TaskStatus:
    status = TaskStatus(state=STATES[task.status])
    if task.status in FAILED_TEXT and task.error:
        status.message.CopyFrom(_agent_message(task.id, task.error))
    return status


def _agent_message(task_id: str, text: str) -> Message:
    msg = new_text_message(text, context_id=task_id, task_id=task_id)
    msg.role = Role.ROLE_AGENT
    return msg


def _artifact(task: Task) -> Artifact | None:
    if task.status not in TERMINAL or task.result is None:
        return None
    if isinstance(task.result, str):
        return new_text_artifact("result", task.result, artifact_id=f"{task.id}-result")
    return new_data_artifact("result", task.result, artifact_id=f"{task.id}-result")


def a2a_task(task: Task) -> A2ATask:
    out = A2ATask(id=task.id, context_id=task.id, status=_status(task))
    artifact = _artifact(task)
    if artifact is not None:
        out.artifacts.append(artifact)
    return out


def _update(task_id: str, state: int, text: str | None = None) -> TaskStatusUpdateEvent:
    status = TaskStatus(state=state)
    if text:
        status.message.CopyFrom(_agent_message(task_id, text))
    return TaskStatusUpdateEvent(task_id=task_id, context_id=task_id, status=status)


def _body(message: Message) -> dict[str, Any]:
    """The task request a message makes: text is the input, or a batch's instruction."""
    text = get_message_text(message).strip()
    data: Any = None
    for part in message.parts:
        if part.WhichOneof("content") == "data":
            data = json_format.MessageToDict(part.data)
            break
    if isinstance(data, dict) and "items" in data:
        body: dict[str, Any] = {"items": data["items"]}
        instruction = text or data.get("instruction")
        if instruction is not None:
            body["instruction"] = instruction
        return body
    return {"input": text} if text else {}


class TaskHandler(RequestHandler):
    def __init__(self, state: TaskAgent) -> None:
        self.state = state

    async def _run(self, call: Any) -> Any:
        try:
            return await call
        except TaskError as e:
            raise _error(e) from None
        except A2AError:
            raise
        except Exception:
            log.exception("An A2A call failed unexpectedly")
            raise InternalError(messages.UNEXPECTED) from None

    async def _create(self, params: SendMessageRequest) -> Task:
        body = _body(params.message)
        config = params.configuration.task_push_notification_config
        if config.url:
            body["webhook_url"] = config.url
        task, _ = await self._run(service.create_task(self.state, body))
        return task

    async def _get(self, task_id: str) -> Task:
        return await self._run(service.found(self.state.store, task_id))

    async def on_get_task(self, params: GetTaskRequest, context: ServerCallContext) -> A2ATask:
        return a2a_task(await self._get(params.id))

    async def on_list_tasks(
        self, params: ListTasksRequest, context: ServerCallContext
    ) -> ListTasksResponse:
        size = params.page_size if 0 < params.page_size <= 100 else 20
        try:
            cursor = int(params.page_token) if params.page_token else None
        except ValueError:
            raise InvalidParamsError(messages.BAD_CURSOR) from None
        # A2A's failed is ours failed, stopped and interrupted
        statuses = [k for k, v in STATES.items() if v == params.status] or None
        tasks, nxt = await self._run(self.state.store.page(statuses, size, cursor))
        return ListTasksResponse(
            tasks=[a2a_task(t) for t in tasks],
            next_page_token="" if nxt is None else str(nxt),
            page_size=size,
        )

    async def on_cancel_task(
        self, params: CancelTaskRequest, context: ServerCallContext
    ) -> A2ATask:
        return a2a_task(await self._run(service.cancel_task(self.state, params.id)))

    async def on_message_send(
        self, params: SendMessageRequest, context: ServerCallContext
    ) -> A2ATask | Message:
        """Creates the task and returns it at once; never waits for the result."""
        return a2a_task(await self._create(params))

    async def on_message_send_stream(
        self, params: SendMessageRequest, context: ServerCallContext
    ) -> AsyncGenerator[Event]:
        task = await self._create(params)
        yield a2a_task(task)
        async for event in self._events(task.id):
            yield event

    async def on_subscribe_to_task(
        self, params: SubscribeToTaskRequest, context: ServerCallContext
    ) -> AsyncGenerator[Event]:
        task = await self._get(params.id)
        yield a2a_task(task)
        async for event in self._events(task.id):
            yield event

    async def _events(self, task_id: str) -> AsyncGenerator[Event]:
        """`_stream`, with an unexpected failure shown as the plain sentence."""
        try:
            async for event in self._stream(task_id):
                yield event
        except A2AError:
            raise
        except Exception:
            log.exception("An A2A stream failed unexpectedly")
            raise InternalError(messages.UNEXPECTED) from None

    async def _stream(self, task_id: str) -> AsyncGenerator[Event]:
        """Status and artifact updates from `task_events`. Progress (a note, a finished
        item) is a `working` update with the sentence; the end is the artifact, then the
        final status."""
        store = self.state.store
        async for e in service.iter_events(self.state, task_id):
            if e is None:
                continue
            if e.type == "status" and e.key == "status:end":
                task = await store.get(task_id)
                if task is None:
                    return
                artifact = _artifact(task)
                if artifact is not None:
                    yield TaskArtifactUpdateEvent(
                        task_id=task_id, context_id=task_id, artifact=artifact, last_chunk=True
                    )
                yield TaskStatusUpdateEvent(
                    task_id=task_id, context_id=task_id, status=_status(task)
                )
                return
            if e.type == "status":
                yield _update(
                    task_id, STATES.get(e.data.get("status"), TaskState.TASK_STATE_WORKING)
                )
            elif e.type == "note":
                yield _update(task_id, TaskState.TASK_STATE_WORKING, str(e.data.get("text", "")))
            elif e.type == "item_done":
                text = f"Item {e.data.get('index')} {e.data.get('status')}."
                yield _update(task_id, TaskState.TASK_STATE_WORKING, text)

    # ---- push notifications: the task's webhook

    def _config(self, task: Task) -> TaskPushNotificationConfig:
        return TaskPushNotificationConfig(id=task.id, task_id=task.id, url=task.webhook_url or "")

    async def on_create_task_push_notification_config(
        self, params: TaskPushNotificationConfig, context: ServerCallContext
    ) -> TaskPushNotificationConfig:
        task = await self._run(service.set_webhook(self.state, params.task_id, params.url))
        return self._config(task)

    async def on_get_task_push_notification_config(
        self, params: GetTaskPushNotificationConfigRequest, context: ServerCallContext
    ) -> TaskPushNotificationConfig:
        task = await self._run(service.found(self.state.store, params.task_id))
        if not task.webhook_url:
            raise InvalidParamsError(messages.NO_WEBHOOK)
        return self._config(task)

    async def on_list_task_push_notification_configs(
        self, params: ListTaskPushNotificationConfigsRequest, context: ServerCallContext
    ) -> ListTaskPushNotificationConfigsResponse:
        task = await self._run(service.found(self.state.store, params.task_id))
        configs = [self._config(task)] if task.webhook_url else []
        return ListTaskPushNotificationConfigsResponse(configs=configs)

    async def on_delete_task_push_notification_config(
        self, params: DeleteTaskPushNotificationConfigRequest, context: ServerCallContext
    ) -> None:
        await self._run(service.set_webhook(self.state, params.task_id, None))

    async def on_get_extended_agent_card(
        self, params: GetExtendedAgentCardRequest, context: ServerCallContext
    ) -> AgentCard:
        raise ExtendedAgentCardNotConfiguredError


def agent_card(config: AgentConfig, url: str) -> AgentCard:
    template = config.template
    json_out = spec_of(config).output == "json"
    version = config.plan_version if config.plan_version is not None else 1
    return AgentCard(
        name=config.name,
        description=config.job,
        version=str(version),
        supported_interfaces=[
            AgentInterface(url=url, protocol_binding="JSONRPC", protocol_version="1.0"),
            AgentInterface(url=url, protocol_binding="JSONRPC", protocol_version="0.3"),
        ],
        capabilities=AgentCapabilities(streaming=True, push_notifications=True),
        default_input_modes=["text/plain", "application/json"],
        default_output_modes=["application/json" if json_out else "text/plain"],
        skills=[
            AgentSkill(
                id=template,
                name=config.name,
                description=config.job,
                tags=[template],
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


def build_a2a(state: TaskAgent) -> list[BaseRoute]:
    """The card and RPC routes. The card names the agent's public URL (else the request's
    base URL) + `/a2a`."""
    config = state.config

    async def card(request: Request) -> JSONResponse:
        base = state.public_url or str(request.base_url)
        return JSONResponse(agent_card_to_dict(agent_card(config, base.rstrip("/") + RPC_PATH)))

    return [
        Route(CARD_PATH, card, methods=["GET"]),
        *create_jsonrpc_routes(TaskHandler(state), RPC_PATH, enable_v0_3_compat=True),
    ]
