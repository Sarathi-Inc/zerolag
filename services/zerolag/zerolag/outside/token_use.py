"""A personal token's employee tasks and Delegate: one function per call, shared by `/mcp`'s
tools (`account_mcp`) and `/v1`'s routes (`public_api/routes_use`), so both surfaces answer
the same. Each opens its own sessions and commits its own writes (as the intake does); the
caller checks the permission and records the event. Refusals are `OutsideRefused`.

With `use`: the token's employees and their tasks; with `delegate`: Delegate tasks and replies;
`get_task` and `cancel_task` reach a task this token started (without `use`, only its Delegate
tasks).
"""

from typing import Any

from fastapi import FastAPI
from pydantic import BaseModel, ValidationError
from sqlalchemy import select

from zerolag.builder.models import Project
from zerolag.employees.identity import NotAnEmployee, load_plan
from zerolag.employees.models import Employee
from zerolag.employees.names import join_shown_name, shown_name
from zerolag.outside import intake, tokens
from zerolag.outside import tasks as ot
from zerolag.outside.keys import NOT_FOUND, OutsideRefused
from zerolag.outside.mcp import Started
from zerolag.outside.models import EmployeeTask, PersonalToken
from zerolag.outside.permissions import has

ROLE_MAX = 200
USE_OR_DELEGATE = ("use", "delegate")  # a task's own calls: an employee's or Delegate's
TWO_NAMED = "Two AI employees have that name. Use its slug."
DEFAULT_NAME = "AI employee"


class EmployeeEntry(BaseModel):
    name: str
    slug: str | None
    role: str
    status: str


async def _own_task(app: FastAPI, token: PersonalToken, task_id: str) -> EmployeeTask:
    """A task this token started. Without `use` only its Delegate tasks (no employee): an
    employee's task is not found, like one that doesn't exist."""
    task = await intake.own_task(app, token, task_id)
    if task.employee_id is not None and not has(token, "use"):
        raise OutsideRefused(404, ot.TASK_NOT_FOUND)
    return task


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


async def find(app: FastAPI, token: PersonalToken, wanted: str) -> Employee:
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


async def list_employees(app: FastAPI, token: PersonalToken) -> list[EmployeeEntry]:
    return [
        EmployeeEntry(name=name, slug=e.slug, role=await _role(app, e), status=e.status)
        for e, name in await _reachable(app, token)
    ]


async def ask_employee(
    app: FastAPI,
    token: PersonalToken,
    employee: Employee,
    input: Any,
    data: Any = None,
) -> Started:
    """Hand `employee` (from `find`) a task. `input` and `data` are checked by the intake."""
    task = await intake.start(app, employee, token, {"input": input, "data": data}, None)
    return Started(task_id=task.id, status=task.status)


async def get_task(app: FastAPI, token: PersonalToken, task_id: str) -> dict[str, Any]:
    return await ot.view(app, await _own_task(app, token, task_id), for_token=True)


async def cancel_task(app: FastAPI, token: PersonalToken, task_id: str) -> dict[str, Any]:
    task = await ot.cancel(app, await _own_task(app, token, task_id))
    return await ot.view(app, task, for_token=True)


async def ask_delegate(app: FastAPI, token: PersonalToken, input: Any) -> Started:
    task = await intake.start(app, None, token, {"input": input}, None)
    return Started(task_id=task.id, status=task.status)


async def reply(app: FastAPI, token: PersonalToken, task_id: str, answer: Any) -> Started:
    """Answer the question a task this token started ended with. Without `use` only its
    Delegate tasks: an employee's task is not found, as for `get_task` (`reply` needs only
    `delegate`)."""
    await _own_task(app, token, task_id)
    task = await ot.reply(app, token, task_id, answer)
    return Started(task_id=task.id, status=task.status)
