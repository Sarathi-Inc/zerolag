"""The A2A surface: the agent card at `/.well-known/agent-card.json` (public) and JSON-RPC
`message/send` at `/a2a`, built on the `a2a-sdk` server components. Each message is one run.
"""

import logging
from typing import Any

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

from .runs import Runner
from .settings import Settings
from .store import UNEXPECTED, ConversationNotFound, InvalidInput

log = logging.getLogger("agent.a2a")

CARD_PATH = "/.well-known/agent-card.json"
RPC_PATH = "/a2a"


class RunFailed(Exception):
    """Sent back as the JSON-RPC error; the message is safe to show."""


class Executor(AgentExecutor):
    def __init__(self, runner: Runner) -> None:
        self.runner = runner

    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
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


def agent_card(spec: dict[str, Any], url: str) -> AgentCard:
    template = str(spec["template"]).split("@")[0]
    json_out = (spec.get("output") or {}).get("format") == "json"
    return AgentCard(
        name=spec["name"],
        description=spec["job"],
        version=str(spec.get("plan_version", 1)),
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
                name=spec["name"],
                description=spec["job"],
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


def build_a2a(runner: Runner, settings: Settings) -> list[BaseRoute]:
    spec = settings.spec
    handler = DefaultRequestHandler(
        agent_executor=Executor(runner),
        task_store=InMemoryTaskStore(),
        agent_card=agent_card(spec, RPC_PATH),
    )

    async def card(request: Request) -> JSONResponse:
        base = settings.public_url or str(request.base_url)
        return JSONResponse(agent_card_to_dict(agent_card(spec, base.rstrip("/") + RPC_PATH)))

    return [
        Route(CARD_PATH, card, methods=["GET"]),
        *create_jsonrpc_routes(handler, RPC_PATH, enable_v0_3_compat=True),
    ]
