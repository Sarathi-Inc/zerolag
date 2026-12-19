"""A token's AI employee tasks and Delegate on `/v1`: the `/mcp` tools of the same names, on the
same functions (`outside/token_use`), so both surfaces answer the same and a task started on
one is read on the other.

- `GET /v1/employees` (`use`): the employees the token reaches, `{"employees": [...]}`.
- `POST /v1/employees/{employee}/tasks` (`use`), `{"input": str, "data"?: object}`: 202 with
  the task's id. `employee` is its slug or its name, as `ask_employee` takes it.
- `GET /v1/tasks/{task_id}`, `POST /v1/tasks/{task_id}/cancel` (`use` or `delegate`): a task
  this token started (without `use`, only its Delegate tasks); another token's is a 404.
- `POST /v1/delegate` (`delegate`), `{"input": str}`: 202 with the task's id.
- `POST /v1/tasks/{task_id}/reply` (`delegate`), `{"answer": str}`: the question a task ended
  with answered; 202 with the new task's id.

The task view wraps what the agent wrote as untrusted data (its approval card too). Tokens
never send webhooks or limits here, as on `/mcp`.
"""

from typing import Any

from fastapi.responses import JSONResponse

from zerolag.outside import token_use as use
from zerolag.outside.intake import UNKNOWN_FIELD
from zerolag.outside.keys import OutsideRefused
from zerolag.public_api.body import created, json_body
from zerolag.public_api.core import STATE_PROJECT, Ctx, call

BAD_TASK = 'Send {"input": …} with the task in plain words, and optional "data" as an object.'
BAD_DELEGATE = 'Send {"input": …} with the task in plain words.'
BAD_REPLY = 'Send {"answer": …} with the answer in plain words.'


async def _body(ctx: Ctx, sentence: str, fields: frozenset[str]) -> dict[str, Any]:
    body = await json_body(ctx.request, sentence)
    if any(name not in fields for name in body):
        raise OutsideRefused(400, UNKNOWN_FIELD)
    return body


@call("GET", "/v1/employees", "list_employees", "use")
async def list_employees(ctx: Ctx) -> dict[str, Any]:
    """The AI employees this token may give tasks to."""
    entries = await use.list_employees(ctx.request.app, ctx.token)
    return {"employees": [e.model_dump() for e in entries]}


ASK_EMPLOYEE_BODY = {
    "input": "text, 1 to 8,000 characters: the task",
    "data": "optional JSON object, up to 256 KB: data for the task",
}


@call("POST", "/v1/employees/{employee}/tasks", "ask_employee", "use", body=ASK_EMPLOYEE_BODY)
async def ask_employee(ctx: Ctx, employee: str) -> JSONResponse:
    """Give an AI employee a task; actions still wait for approval."""
    body = await _body(ctx, BAD_TASK, frozenset({"input", "data"}))
    app = ctx.request.app
    found = await use.find(app, ctx.token, employee)
    setattr(ctx.request.state, STATE_PROJECT, found.project_id)
    started = await use.ask_employee(app, ctx.token, found, body.get("input"), body.get("data"))
    return created(started.model_dump(), 202)


@call("GET", "/v1/tasks/{task_id}", "get_task", use.USE_OR_DELEGATE)
async def get_task(ctx: Ctx, task_id: str) -> dict[str, Any]:
    """One task's status, reply and what it is waiting for."""
    return await use.get_task(ctx.request.app, ctx.token, task_id)


@call("POST", "/v1/tasks/{task_id}/cancel", "cancel_task", use.USE_OR_DELEGATE)
async def cancel_task(ctx: Ctx, task_id: str) -> dict[str, Any]:
    """Cancel a task that hasn't finished."""
    return await use.cancel_task(ctx.request.app, ctx.token, task_id)


ASK_DELEGATE_BODY = {
    "input": "text, 1 to 8,000 characters: what Delegate should do",
}


@call("POST", "/v1/delegate", "ask_delegate", "delegate", body=ASK_DELEGATE_BODY)
async def ask_delegate(ctx: Ctx) -> JSONResponse:
    """Ask Delegate to do something across your account."""
    body = await _body(ctx, BAD_DELEGATE, frozenset({"input"}))
    started = await use.ask_delegate(ctx.request.app, ctx.token, body.get("input"))
    return created(started.model_dump(), 202)


REPLY_BODY = {
    "answer": "text, 1 to 8,000 characters: your answer",
}


@call("POST", "/v1/tasks/{task_id}/reply", "reply", "delegate", body=REPLY_BODY)
async def reply(ctx: Ctx, task_id: str) -> JSONResponse:
    """Answer the question a task this token started is waiting on."""
    body = await _body(ctx, BAD_REPLY, frozenset({"answer"}))
    started = await use.reply(ctx.request.app, ctx.token, task_id, body.get("answer"))
    return created(started.model_dump(), 202)
