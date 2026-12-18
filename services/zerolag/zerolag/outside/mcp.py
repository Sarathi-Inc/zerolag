"""An AI employee's MCP surface at `/employees/<slug>/mcp` (streamable HTTP, stateless, JSON
answers): `start_task`, `get_task`, `cancel_task`, on the same intake and task views as REST.

One server serves every employee: `KeyGuard` in front of it finds the employee and key (or use
token) from the slug and the bearer, and each tool reads that caller. Refusals inside a call are
`ToolError`s with REST's sentences. The session manager runs in the API's lifespan.
"""

import logging
from collections.abc import Awaitable
from typing import Any

from fastapi import FastAPI
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import BaseModel
from starlette.applications import Starlette
from starlette.routing import Route

from zerolag.outside import intake, routes
from zerolag.outside import tasks as ot
from zerolag.outside.guard import KeyGuard, caller
from zerolag.outside.keys import OutsideRefused

log = logging.getLogger(__name__)

PATH = "/employees/{slug}/mcp"
NAME = "Zerolag AI employee"
INSTRUCTIONS = (
    "Hand this AI employee a task. Actions that change things wait for its owner's approval."
)
UNEXPECTED = "Something went wrong. Try again."


class Started(BaseModel):
    task_id: str
    status: str


async def _guarded[T](call: Awaitable[T]) -> T:
    try:
        return await call
    except OutsideRefused as exc:
        raise ToolError(exc.sentence) from None
    except Exception as exc:  # noqa: BLE001  (its type only: a message may hold data)
        log.error("an MCP tool call failed: %s", type(exc).__name__)
        raise ToolError(UNEXPECTED) from None


async def _audited[T](app: FastAPI, name: str, call: Awaitable[T]) -> T:
    """`_guarded`, with a use token's call recorded in its audit log as `name` (its `/mcp`
    name) before the tool answers."""
    status = 500

    async def run() -> T:
        nonlocal status
        try:
            answer = await call
        except OutsideRefused as exc:
            status = exc.status
            raise
        status = 200
        return answer

    try:
        return await _guarded(run())
    finally:
        who = caller()
        await routes.audited(app, who.key, name, who.employee, status)


def build(app: FastAPI) -> tuple[MCPServer, Starlette]:
    """The server (its session manager must run in the app's lifespan) and its own app."""
    server = MCPServer(name=NAME, instructions=INSTRUCTIONS)

    @server.tool(
        description=(
            "Hand the AI employee a task in plain words, with optional data as a JSON object. "
            "Returns the task's id at once; check on it with get_task."
        )
    )
    async def start_task(input: str, data: dict | None = None) -> Started:
        async def start() -> Started:
            who = caller()  # set by KeyGuard; the stateless handler runs in its context
            body = {"input": input, "data": data}
            task = await intake.start(app, who.employee, who.key, body, None)
            return Started(task_id=task.id, status=task.status)

        return await _audited(app, "ask_employee", start())

    @server.tool(description="A task's status, its approvals and, once it has ended, its result.")
    async def get_task(task_id: str) -> dict[str, Any]:
        async def get() -> dict[str, Any]:
            task = await intake.own_task(app, caller().key, task_id)
            return await ot.view(app, task)

        return await _audited(app, "get_task", get())

    @server.tool(description="Stop a task. Asking again, or for an ended task, changes nothing.")
    async def cancel_task(task_id: str) -> dict[str, Any]:
        async def cancel() -> dict[str, Any]:
            task = await ot.cancel(app, await intake.own_task(app, caller().key, task_id))
            return await ot.view(app, task)

        return await _audited(app, "cancel_task", cancel())

    # Must stay even though the route doesn't serve this app: it creates `session_manager`.
    inner = server.streamable_http_app(
        stateless_http=True,
        json_response=True,
        # Every request carries the bearer key, which a DNS-rebinding page can't send.
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    return server, inner


def route(server: MCPServer) -> Route:
    """The guarded route. The session manager's handler doesn't read the path, so the route
    calls it directly (no path rewrite); a `Route`, not a `Mount`, so the bare path answers."""
    endpoint = KeyGuard(server.session_manager.handle_request)
    return Route(PATH, endpoint=endpoint)  # every method: the guard first, then the transport
