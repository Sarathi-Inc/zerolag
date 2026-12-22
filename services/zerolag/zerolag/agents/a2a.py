"""The A2A surface, ported from the chat and io skeletons' app/a2a.py: the agent card at
`/.well-known/agent-card.json` (public) and JSON-RPC `message/send` at `/a2a` (v1.0 and
v0.3), built on the `a2a-sdk` server components. Each message is one run; a chat agent's
contextId is a conversation.
"""

import logging
from collections.abc import Callable

from a2a.helpers.proto_helpers import get_message_text, new_text_message
from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events import EventQueue
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.request_handlers.response_helpers import agent_card_to_dict
from a2a.server.routes import create_jsonrpc_routes
from a2a.server.tasks import InMemoryTaskStore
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
from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.routing import BaseRoute, Route

from zerolag.agents.config import AgentConfig
from zerolag.agents.runs import Runner
from zerolag.agents.store import UNEXPECTED, ConversationNotFound, InvalidInput

log = logging.getLogger("zerolag.agents.a2a")

CARD_PATH = "/.well-known/agent-card.json"
RPC_PATH = "/a2a"


TOO_MANY_MESSAGE = "Too many agent runs are going at once. Try again in a moment."

# Takes one run slot (the router's ceilings): its release, or None when none is free.
RunSlot = Callable[[], Callable[[], None] | None]


class RunFailed(Exception):
    """Sent back as the JSON-RPC error; the message is safe to show."""


class Executor(AgentExecutor):
    """`run_slot`: each message's run holds a slot for its whole life. The SDK may run the
    executor after the HTTP answer (a non-blocking send, a caller gone), so the ceiling is
    counted here, not per request."""

    def __init__(self, runner: Runner, run_slot: RunSlot | None = None) -> None:
        self.runner = runner
        self.run_slot = run_slot

    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        release = self.run_slot() if self.run_slot is not None else _nothing
        if release is None:
            raise RunFailed(TOO_MANY_MESSAGE)
        try:
            await self._execute(context, event_queue)
        finally:
            release()

    async def _execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        text = get_message_text(context.message) if context.message else ""
        try:
            conversation_id = await self.runner.conversation_for_context(context.context_id)
            result = await self.runner.run(text, conversation_id)
        except InvalidInput as e:
            raise RunFailed(str(e)) from None
        except ConversationNotFound:
            raise RunFailed("No conversation with that id.") from None
        except Exception:
            log.exception("An A2A message failed unexpectedly")
            raise RunFailed(UNEXPECTED) from None
        if result.status != "succeeded":
            raise RunFailed(result.error or UNEXPECTED)
        await event_queue.enqueue_event(
            new_text_message(
                result.output or "", context_id=context.context_id, task_id=context.task_id
            )
        )

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        return None  # runs are short and synchronous; there is nothing to cancel


def agent_card(config: AgentConfig, url: str) -> AgentCard:
    template = config.template
    json_out = config.output_format == "json"
    version = config.plan_version if config.plan_version is not None else 1
    return AgentCard(
        name=config.name,
        description=config.job,
        version=str(version),
        supported_interfaces=[
            AgentInterface(url=url, protocol_binding="JSONRPC", protocol_version="1.0"),
            AgentInterface(url=url, protocol_binding="JSONRPC", protocol_version="0.3"),
        ],
        capabilities=AgentCapabilities(streaming=False, push_notifications=False),
        default_input_modes=["text/plain"],
        default_output_modes=["application/json" if json_out else "text/plain"],
        skills=[
            AgentSkill(
                id=template,
                name=config.name,
                description=config.job,
                tags=[template],
                input_modes=["text/plain"],
            )
        ],
        security_schemes={
            "bearer": SecurityScheme(
                http_auth_security_scheme=HTTPAuthSecurityScheme(scheme="bearer")
            )
        },
        security_requirements=[SecurityRequirement(schemes={"bearer": StringList()})],
    )


def _nothing() -> None:
    return None


def build_a2a(
    runner: Runner,
    config: AgentConfig,
    public_url: str | None,
    run_slot: RunSlot | None = None,
) -> list[BaseRoute]:
    """The card names `public_url` (else the request's base URL) + `/a2a`. With `run_slot`,
    every message's run counts against the ceilings it takes from (else none)."""
    handler = DefaultRequestHandler(
        agent_executor=Executor(runner, run_slot),
        task_store=InMemoryTaskStore(),
        agent_card=agent_card(config, RPC_PATH),
    )

    async def card(request: Request) -> JSONResponse:
        base = public_url or str(request.base_url)
        return JSONResponse(agent_card_to_dict(agent_card(config, base.rstrip("/") + RPC_PATH)))

    return [
        Route(CARD_PATH, card, methods=["GET"]),
        *create_jsonrpc_routes(handler, RPC_PATH, enable_v0_3_compat=True),
    ]
