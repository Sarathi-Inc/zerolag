"""One intake for tasks from outside, whichever surface they come in by (REST, MCP, A2A).

`start` checks a request's fields, hands back the task of a repeated idempotency key before
anything else, then applies the hourly and spending limits and makes the task. Refusals are
`OutsideRefused` with the statuses and sentences REST has always answered with.
"""

import json
from datetime import UTC, datetime, timedelta

from fastapi import FastAPI
from sqlalchemy import func, select

from zerolag.accounts.models import User
from zerolag.employees.models import Employee
from zerolag.outside import tasks as ot
from zerolag.outside.keys import NOT_FOUND, OutsideRefused
from zerolag.outside.models import EmployeeKey, EmployeeTask
from zerolag.outside.webhooks import BAD_WEBHOOK_URL, BadWebhookUrl, check_url
from zerolag.proxy.limits import spend_refusal
from zerolag.proxy.tokens import ModelToken

MAX_INPUT = 8000
MAX_DATA = 256 * 1024  # bytes of `data` as JSON
RETRY_AFTER_S = 60
FIELDS = frozenset({"input", "data", "limits", "webhook_url"})
LIMIT_FIELDS = {"max_steps": int, "max_usd": float, "max_minutes": int}

TOO_FAST = "Too many requests for this key. Try again in a minute."
TASK_NOT_FOUND = "There's no task with that id."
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


async def _check_can_start(app: FastAPI, employee: Employee, key: EmployeeKey) -> None:
    """Tasks an hour for this key, then the owner's spending limits (the agents' share
    included, as for the employee's own model calls)."""
    settings = app.state.settings
    now = datetime.now(UTC)
    async with app.state.sessionmaker() as db:
        made = await db.scalar(
            select(func.count())
            .select_from(EmployeeTask)
            .where(
                EmployeeTask.key_id == key.id, EmployeeTask.created_at > now - timedelta(hours=1)
            )
        )
        if (made or 0) >= settings.outside_tasks_per_hour:
            raise OutsideRefused(429, TOO_FAST, RETRY_AFTER_S)
        user = await db.get(User, employee.owner_id)
        if user is None:
            raise OutsideRefused(404, NOT_FOUND)
        # Not stored: only its purpose and owner decide which limits apply.
        token = ModelToken(owner_id=employee.owner_id, purpose="employee")
        refusal = await spend_refusal(db, token, user, settings, now)
    if refusal is not None:  # the status the model gateway answers deployed agents with
        raise OutsideRefused(429, refusal.sentence)


async def _existing(app: FastAPI, key: EmployeeKey, idem: str | None) -> EmployeeTask | None:
    if idem is None:
        return None
    async with app.state.sessionmaker() as db:
        return await db.scalar(
            select(EmployeeTask).where(
                EmployeeTask.key_id == key.id, EmployeeTask.idempotency_key == idem
            )
        )


async def start(
    app: FastAPI,
    employee: Employee,
    key: EmployeeKey,
    body: dict,
    idempotency_key: str | None,
) -> EmployeeTask:
    """Validate `body` (`input`, `data`, `limits`, `webhook_url`), then make the task."""
    if any(name not in FIELDS for name in body):
        raise OutsideRefused(400, UNKNOWN_FIELD)
    input_, data, limits, webhook = _input(body), _data(body), _limits(body), _webhook(body)
    task = await _existing(app, key, idempotency_key)  # a retry gets its task back, never refused
    if task is None:
        await _check_can_start(app, employee, key)
        task = await ot.create_task(
            app,
            employee,
            key,
            input=input_,
            data=data,
            limits=limits,
            webhook_url=webhook,
            idempotency_key=idempotency_key,
        )
    return task


async def own_task(app: FastAPI, key: EmployeeKey, task_id: str) -> EmployeeTask:
    async with app.state.sessionmaker() as db:
        task = await db.scalar(
            select(EmployeeTask).where(EmployeeTask.id == task_id, EmployeeTask.key_id == key.id)
        )
    if task is None:
        raise OutsideRefused(404, TASK_NOT_FOUND)
    return task
