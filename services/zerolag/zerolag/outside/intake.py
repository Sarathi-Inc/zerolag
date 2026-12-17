"""One intake for tasks from outside, whichever surface they come in by (REST, MCP, A2A).

`start` checks a request's fields, hands back the task of a repeated idempotency key before
anything else, then applies the hourly and spending limits and makes the task. Refusals are
`OutsideRefused` with the statuses and sentences REST has always answered with.

The caller is an employee's key, or the owner's personal token (on one of its employees, or
on Delegate with no employee).
"""

import json
from datetime import UTC, datetime, timedelta

from fastapi import FastAPI
from sqlalchemy import func, select

from zerolag.accounts.models import User
from zerolag.employees.models import Employee
from zerolag.outside import tasks as ot
from zerolag.outside.keys import NOT_FOUND, OutsideRefused
from zerolag.outside.models import EmployeeKey, EmployeeTask, PersonalToken
from zerolag.outside.permissions import has
from zerolag.outside.webhooks import BAD_WEBHOOK_URL, BadWebhookUrl, check_url
from zerolag.proxy.limits import spend_refusal
from zerolag.proxy.tokens import ModelToken

Caller = EmployeeKey | PersonalToken
MAX_INPUT = 8000
MAX_DATA = 256 * 1024  # bytes of `data` as JSON
RETRY_AFTER_S = 60
FIELDS = frozenset({"input", "data", "limits", "webhook_url"})
TOKEN_FIELDS = frozenset({"input", "data", "limits"})
LIMIT_FIELDS = {"max_steps": int, "max_usd": float, "max_minutes": int}

TOO_FAST = "Too many requests for this key. Try again in a minute."
TOO_FAST_TOKEN = "Too many requests for this token. Try again in a minute."
TASK_NOT_FOUND = ot.TASK_NOT_FOUND
NO_DELEGATE = "This token can't reach Delegate."
UNKNOWN_FIELD = "The request body has a field that isn't allowed."
BAD_INPUT = "The input must be text of 1 to 8,000 characters."
BAD_DATA = "The data must be a JSON object of at most 256 KB."
BAD_LIMITS = "Limits must be an object with max_steps, max_usd or max_minutes."
BAD_LIMIT = "Each limit must be a number more than zero (max_steps and max_minutes whole)."


def _input(body: dict) -> str:
    value = body.get("input")
    if not isinstance(value, str) or not value.strip() or len(value) > MAX_INPUT:
        raise OutsideRefused(422, BAD_INPUT)
    return value


def _data(body: dict) -> dict | None:
    value = body.get("data")
    if value is None:
        return None
    if not isinstance(value, dict):
        raise OutsideRefused(422, BAD_DATA)
    if len(json.dumps(value, ensure_ascii=False).encode()) > MAX_DATA:
        raise OutsideRefused(422, BAD_DATA)
    return value


def _limits(body: dict) -> dict | None:
    value = body.get("limits")
    if value is None:
        return None
    if not isinstance(value, dict) or any(name not in LIMIT_FIELDS for name in value):
        raise OutsideRefused(422, BAD_LIMITS)
    for name, kind in LIMIT_FIELDS.items():
        given = value.get(name)
        if given is None:
            continue
        number = isinstance(given, int | float) and not isinstance(given, bool)
        if not number or given <= 0 or (kind is int and not isinstance(given, int)):
            raise OutsideRefused(422, BAD_LIMIT)
    return value


def _webhook(body: dict) -> str | None:
    value = body.get("webhook_url")
    if value is None:
        return None
    try:
        return check_url(value)
    except BadWebhookUrl:
        raise OutsideRefused(422, BAD_WEBHOOK_URL) from None


def _reaches(token: PersonalToken, employee: Employee | None) -> None:
    """A token starts tasks only on its employees (`use`), and on Delegate with `delegate`."""
    if employee is None:
        if not has(token, "delegate"):
            raise OutsideRefused(403, NO_DELEGATE)
    elif (
        employee.owner_id != token.owner_id
        or not has(token, "use")
        or not (token.all_agents or employee.project_id in (token.project_ids or []))
    ):
        raise OutsideRefused(404, NOT_FOUND)


async def check_can_start(app: FastAPI, caller: Caller) -> None:
    """Tasks an hour for this key or token, then the owner's spending limits (the agents'
    share included, as for the employee's own model calls)."""
    settings = app.state.settings
    now = datetime.now(UTC)
    token = isinstance(caller, PersonalToken)
    column = EmployeeTask.token_id if token else EmployeeTask.key_id
    async with app.state.sessionmaker() as db:
        made = await db.scalar(
            select(func.count())
            .select_from(EmployeeTask)
            .where(column == caller.id, EmployeeTask.created_at > now - timedelta(hours=1))
        )
        if (made or 0) >= settings.outside_tasks_per_hour:
            raise OutsideRefused(429, TOO_FAST_TOKEN if token else TOO_FAST, RETRY_AFTER_S)
        user = await db.get(User, caller.owner_id)
        if user is None:
            raise OutsideRefused(404, NOT_FOUND)
        # Not stored: only its purpose, owner and personal token decide which limits apply (both purposes
        # spend from the agents' share).
        model_token = ModelToken(
            owner_id=caller.owner_id,
            purpose="employee",
            personal_token_id=caller.id if token else None,
        )
        refusal = await spend_refusal(db, model_token, user, settings, now)
    if refusal is not None:  # the status the model gateway answers deployed agents with
        raise OutsideRefused(429, refusal.sentence)


async def _existing(app: FastAPI, caller: Caller, idem: str | None) -> EmployeeTask | None:
    if idem is None:
        return None
    column = EmployeeTask.token_id if isinstance(caller, PersonalToken) else EmployeeTask.key_id
    async with app.state.sessionmaker() as db:
        return await db.scalar(
            select(EmployeeTask).where(column == caller.id, EmployeeTask.idempotency_key == idem)
        )


async def start(
    app: FastAPI,
    employee: Employee | None,
    caller: Caller,
    body: dict,
    idempotency_key: str | None,
) -> EmployeeTask:
    """Validate `body` (`input`, `data`, `limits`, and for a key `webhook_url`), then make
    the task. `employee` None with a personal token: a Delegate task."""
    token = caller if isinstance(caller, PersonalToken) else None
    allowed = TOKEN_FIELDS if token is not None else FIELDS  # tokens never send webhooks
    if any(name not in allowed for name in body):
        raise OutsideRefused(400, UNKNOWN_FIELD)
    if token is not None:
        _reaches(token, employee)
    elif employee is None:
        raise ValueError("a key's task needs its AI employee")
    input_, data, limits, webhook = _input(body), _data(body), _limits(body), _webhook(body)
    task = await _existing(app, caller, idempotency_key)  # a retry gets its task back
    if task is None:
        await check_can_start(app, caller)
        task = await ot.create_task(
            app,
            employee,
            caller,
            input=input_,
            data=data,
            limits=limits,
            webhook_url=webhook,
            idempotency_key=idempotency_key,
        )
    return task


async def own_task(app: FastAPI, caller: Caller, task_id: str) -> EmployeeTask:
    """The caller's task: its `key_id` or `token_id` is the caller's."""
    column = EmployeeTask.token_id if isinstance(caller, PersonalToken) else EmployeeTask.key_id
    async with app.state.sessionmaker() as db:
        task = await db.scalar(
            select(EmployeeTask).where(EmployeeTask.id == task_id, column == caller.id)
        )
    if task is None:
        raise OutsideRefused(404, TASK_NOT_FOUND)
    return task
