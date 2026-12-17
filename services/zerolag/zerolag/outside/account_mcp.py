"""Zerolag's own MCP server at `/mcp`, for the owner's AI tools (Claude Code, Cursor) holding a
personal token: `list_employees`, `ask_employee`, `get_task`, `cancel_task`, and with the
token's Delegate switch on, `ask_delegate` and `reply`. Streamable HTTP, stateless, JSON
answers, like an employee's own MCP surface (`outside/mcp.py`), on the same intake and task
views.

`KeyGuard(mode="token")` in front finds the token from the bearer; each tool reads it. The
tool list is built per request: the server's `list_tools` leaves the Delegate tools out when
the calling token can't ask Delegate, and those tools refuse such a token too. Refusals are
`ToolError`s with plain sentences. The session manager runs in the API's lifespan.
"""

import logging
from collections.abc import Awaitable
from typing import Any

from fastapi import FastAPI
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import Tool as MCPTool
from pydantic import BaseModel, ValidationError
from sqlalchemy import select
from starlette.applications import Starlette
from starlette.routing import Route

from zerolag.builder.models import Project
from zerolag.employees.identity import NotAnEmployee, load_plan
from zerolag.employees.models import Employee
from zerolag.employees.names import join_shown_name, shown_name
from zerolag.outside import audit, intake, tokens
from zerolag.outside import tasks as ot
from zerolag.outside.guard import KeyGuard, token_caller
from zerolag.outside.keys import NOT_FOUND, OutsideRefused
from zerolag.outside.mcp import Started, _guarded
from zerolag.outside.models import PersonalToken
from zerolag.outside.permissions import has

log = logging.getLogger(__name__)
PATH = "/mcp"
NAME = "Zerolag"
INSTRUCTIONS = (
    "Hand your AI employees tasks and follow them. Actions that change things wait for your "
    "approval."
)
DELEGATE_TOOLS = frozenset({"ask_delegate", "reply"})
ROLE_MAX = 200
NO_DELEGATE = "This token can't ask Delegate."
TWO_NAMED = "Two AI employees have that name. Use its slug."
DEFAULT_NAME = "AI employee"


class EmployeeEntry(BaseModel):
    name: str
    slug: str | None
    role: str
    status: str


class _Server(MCPServer):
    async def list_tools(self) -> list[MCPTool]:
        tools = await super().list_tools()
        if has(token_caller().token, "delegate"):
            return tools
        return [t for t in tools if t.name not in DELEGATE_TOOLS]


def _token() -> PersonalToken:
    return token_caller().token  # set by the guard; the stateless handler runs in its context


def _with_delegate() -> PersonalToken:
    token = _token()
    if not has(token, "delegate"):
        raise OutsideRefused(403, NO_DELEGATE)
    return token


async def _audited[T](
    app: FastAPI, call: str, work: Awaitable[T], seen: dict[str, str] | None = None
) -> T:
    """Runs a tool's work as `_guarded` does, then records and commits the event (in its own
    session) before the tool answers. `seen["project_id"]` is the agent the work reached."""
    token = _token()
    result: tuple[str, int] = ("failed", 500)

    async def run() -> T:
        nonlocal result
        try:
            answer = await work
        except OutsideRefused as exc:
            result = ("refused", exc.status)
            raise
        except Exception:
            result = ("failed", 500)
            raise
        result = ("done", 200)
        return answer

    try:
        return await _guarded(run())
    finally:
        try:
            async with app.state.sessionmaker() as db:
                await audit.record(
                    db, token, call, *result, project_id=(seen or {}).get("project_id")
                )
                await db.commit()
        except Exception as exc:  # noqa: BLE001  (a lost event must not undo the call)
            log.error("a token call could not be recorded: %s", type(exc).__name__)


def _key(text: str) -> str:
    return text.strip().casefold()


async def _reachable(app: FastAPI, token: PersonalToken) -> list[tuple[Employee, str]]:
    """The token's employees, oldest first, each with the name people see (none without
    `use`)."""
    if not has(token, "use"):
        return []
    async with app.state.sessionmaker() as db:
        employees = await tokens.reachable(db, token)
        if not employees:
            return []
        rows = await db.execute(
            join_shown_name(select(Project.id, shown_name()).select_from(Project)).where(
                Project.id.in_([e.project_id for e in employees])
            )
        )
        names = {project_id: name for project_id, name in rows.all()}
    return [(e, names.get(e.project_id) or DEFAULT_NAME) for e in employees]


async def _find(app: FastAPI, token: PersonalToken, wanted: str) -> Employee:
    """The employee `wanted` names: its slug exactly, else its name (trimmed, any case).
    One out of the token's reach is not found, like one that doesn't exist."""
    found = await _reachable(app, token)
    by_slug = [e for e, _ in found if e.slug is not None and e.slug == wanted]
    if by_slug:
        return by_slug[0]
    key = _key(wanted)
    named = [e for e, name in found if key and _key(name) == key]
    if len(named) > 1:
        raise OutsideRefused(409, TWO_NAMED)
    if not named:
        raise OutsideRefused(404, NOT_FOUND)
    return named[0]


async def _role(app: FastAPI, employee: Employee) -> str:
    async with app.state.sessionmaker() as db:
        try:
            plan = await load_plan(db, employee.project_id, employee.prd_version)
        except (NotAnEmployee, ValidationError):
            return ""
    return plan.role.goals[0][:ROLE_MAX]


def build(app: FastAPI) -> tuple[MCPServer, Starlette]:
    """The server (its session manager must run in the app's lifespan) and its own app."""
    server = _Server(name=NAME, instructions=INSTRUCTIONS)

    @server.tool(
        description=(
            "Your AI employees this token reaches: name, slug, role and status (active or "
            "paused). A paused one keeps tasks waiting until it is resumed."
        )
    )
    async def list_employees() -> list[EmployeeEntry]:
        async def listed() -> list[EmployeeEntry]:
            return [
                EmployeeEntry(name=name, slug=e.slug, role=await _role(app, e), status=e.status)
                for e, name in await _reachable(app, _token())
            ]

        return await _audited(app, "list_employees", listed())

    @server.tool(
        description=(
            "Hand an AI employee a task in plain words, with optional data as a JSON object. "
            "`employee` is its slug or its name. Returns the task's id at once; check on it "
            "with get_task."
        )
    )
    async def ask_employee(employee: str, input: str, data: dict | None = None) -> Started:
        seen: dict[str, str] = {}

        async def start() -> Started:
            token = _token()
            found = await _find(app, token, employee)
            seen["project_id"] = found.project_id
            task = await intake.start(app, found, token, {"input": input, "data": data}, None)
            return Started(task_id=task.id, status=task.status)

        return await _audited(app, "ask_employee", start(), seen)

    @server.tool(
        description=(
            "A task's status, its approvals, a question it ended with, and once it has ended, "
            "its result."
        )
    )
    async def get_task(task_id: str) -> dict[str, Any]:
        async def get() -> dict[str, Any]:
            task = await intake.own_task(app, _token(), task_id)
            return await ot.view(app, task)

        return await _audited(app, "get_task", get())

    @server.tool(description="Stop a task. Asking again, or for an ended task, changes nothing.")
    async def cancel_task(task_id: str) -> dict[str, Any]:
        async def cancel() -> dict[str, Any]:
            task = await ot.cancel(app, await intake.own_task(app, _token(), task_id))
            return await ot.view(app, task)

        return await _audited(app, "cancel_task", cancel())

    @server.tool(
        description=(
            "Hand Delegate a task in plain words. Returns the task's id at once; check on it "
            "with get_task. If it ends with a question, answer with reply."
        )
    )
    async def ask_delegate(input: str) -> Started:
        async def start() -> Started:
            task = await intake.start(app, None, _with_delegate(), {"input": input}, None)
            return Started(task_id=task.id, status=task.status)

        return await _audited(app, "ask_delegate", start())

    @server.tool(
        description=(
            "Answer the question a task ended with. The work carries on as a new task; "
            "returns its id."
        )
    )
    async def reply(task_id: str, answer: str) -> Started:
        async def answered() -> Started:
            task = await ot.reply(app, _with_delegate(), task_id, answer)
            return Started(task_id=task.id, status=task.status)

        return await _audited(app, "reply", answered())

    # Must stay even though the route doesn't serve this app: it creates `session_manager`.
    inner = server.streamable_http_app(
        stateless_http=True,
        json_response=True,
        # Every request carries the bearer token, which a DNS-rebinding page can't send.
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    return server, inner


def route(server: MCPServer) -> Route:
    """The guarded route at the exact path, every method: the guard first, then the
    transport (as an employee's MCP route)."""
    return Route(PATH, endpoint=KeyGuard(server.session_manager.handle_request, mode="token"))
