"""The MCP surface of a task agent at `/mcp` (streamable HTTP): `start_task`, `get_task`,
`cancel_task`. A port of the task template's `mcp_server.py`: they call the same `service`
the REST API does, so the rules (body checks, limits, queue cap, idempotency, webhooks) are
the same. Errors are the plain sentences REST sends."""

import logging
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import BaseModel
from starlette.routing import BaseRoute

from zerolag.agents.task import messages, service
from zerolag.agents.task.service import TaskAgent, TaskError

log = logging.getLogger("zerolag.agents.task.mcp")


class Started(BaseModel):
    task_id: str
    status: str


def build_mcp(state: TaskAgent, name: str, job: str) -> tuple[MCPServer, list[BaseRoute]]:
    """The server (its session manager must run in the app's lifespan) and its routes."""
    server = MCPServer(name=name, instructions=job)

    async def guarded(call: Any) -> Any:
        try:
            return await call
        except TaskError as e:
            raise ToolError(e.message) from None
        except Exception:
            log.exception("An MCP call failed unexpectedly")
            raise ToolError(messages.UNEXPECTED) from None

    @server.tool(
        description=(
            f"{job} Starts a long task and returns its task_id at once; "
            "poll it with get_task. Send `input` (a question) or `items` (a list), "
            "and optionally an `instruction`."
        )
    )
    async def start_task(
        input: str | None = None, items: list[Any] | None = None, instruction: str | None = None
    ) -> Started:
        body = {
            k: v
            for k, v in (("input", input), ("items", items), ("instruction", instruction))
            if v is not None
        }
        task, _ = await guarded(service.create_task(state, body))
        return Started(task_id=task.id, status=task.status)

    @server.tool(description="The task's status, progress and, once it has ended, its result.")
    async def get_task(task_id: str) -> dict[str, Any]:
        async def get() -> dict[str, Any]:
            task = await service.found(state.store, task_id)
            return await service.task_json(state.store, task)

        return await guarded(get())

    @server.tool(description="Stop a task. Asking again, or for an ended task, changes nothing.")
    async def cancel_task(task_id: str) -> dict[str, Any]:
        async def cancel() -> dict[str, Any]:
            task = await service.cancel_task(state, task_id)
            return await service.task_json(state.store, task)

        return await guarded(cancel())

    app = server.streamable_http_app(
        streamable_http_path="/mcp",
        stateless_http=True,
        json_response=True,
        # Every request carries the bearer key, which a DNS-rebinding page can't send.
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    return server, list(app.routes)
