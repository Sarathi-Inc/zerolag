"""The REST tasks API (spec §6.6), behind the agent API key like every route.

Test hooks live on `app.state`: `queue_cap` (default 100) and, for events_api.py, `keepalive_s` and
`poll_s`.
"""

import json
import math
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from . import messages, webhooks
from .batch_input import InvalidInput, check_items
from .durable import Draining, Durable
from .limits import Limits, expired
from .settings import Settings
from .taskstore import TERMINAL, IdempotencyConflict, Task, TaskStore

QUEUE_CAP = 100  # queued tasks at most (spec §6.6)
MAX_BODY = 2 * 1024 * 1024 + 64 * 1024  # a batch's 2 MB of items, plus the rest
MAX_KEY = 255
FIELDS = frozenset({"input", "items", "instruction", "limits", "webhook_url"})
LIMIT_KEYS = ("time_minutes", "tool_calls", "cost_usd")
STATUSES = ("queued", "running", *TERMINAL)
WORKFLOWS = {"research": "research_task", "batch": "batch_task"}

router = APIRouter()


def _state(request: Request) -> tuple[Settings, TaskStore, Durable]:
    s = request.app.state
    return s.settings, s.store, s.durable


async def _found(store: TaskStore, task_id: str) -> Task:
    task = await store.get(task_id)
    if task is None:
        raise HTTPException(404, messages.TASK_NOT_FOUND)
    return task


# ---- the task as JSON


def _time(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


def _limits(task: Task) -> dict[str, Any]:
    d = (task.plan_snapshot or {}).get("limits") or {}
    base = Limits()
    time_s = d.get("time_s", base.time_s)
    return {
        "time_minutes": time_s // 60 if time_s % 60 == 0 else time_s / 60,
        "tool_calls": d.get("tool_calls", base.tool_calls),
        "cost_usd": d.get("cost_usd", base.cost_usd),
    }


async def task_json(store: TaskStore, task: Task) -> dict[str, Any]:
    """The task as the API shows it. `result` only once it has ended."""
    counts = await store.item_counts(task.id) if task.shape == "batch" else {}
    plan = await store.plan(task.id)
    notes = await store.notes(task.id)
    out: dict[str, Any] = {
        "id": task.id,
        "status": task.status,
        "shape": task.shape,
        "created_at": _time(task.created_at),
        "started_at": _time(task.started_at),
        "finished_at": _time(task.finished_at),
        "usage": {
            "tokens_in": task.tokens_in,
            "tokens_out": task.tokens_out,
            "cost_usd": task.cost_usd,
            "tool_calls": task.tool_calls,
            "running_s": task.running_s,
        },
        "limits": _limits(task),
        "progress": {
            "items_done": sum(counts.get(s, 0) for s in ("succeeded", "failed", "skipped")),
            "items_total": sum(counts.values()),
            "plan_done": sum(1 for p in plan if p["status"] == "done"),
            "plan_total": len(plan),
            "last_note": notes[-1].text if notes else None,
        },
        "error": task.error,
    }
    if task.status in TERMINAL:
        out["result"] = task.result
    return out


# ---- the request body


async def _body(request: Request) -> dict[str, Any]:
    """The body as a JSON object, read up to MAX_BODY bytes."""
    if int(request.headers.get("content-length") or 0) > MAX_BODY:
        raise HTTPException(413, messages.BODY_TOO_LARGE)
    raw = bytearray()
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > MAX_BODY:
            raise HTTPException(413, messages.BODY_TOO_LARGE)

    def no_constants(name: str) -> None:
        raise ValueError(name)

    def finite(text: str) -> float:
        value = float(text)
        if not math.isfinite(value):  # 1e999: no database stores infinity in JSON
            raise ValueError(text)
        return value

    try:
        body = json.loads(raw, parse_constant=no_constants, parse_float=finite)
    except ValueError:  # also UnicodeDecodeError
        raise HTTPException(400, messages.BAD_BODY) from None
    if not isinstance(body, dict):
        raise HTTPException(400, messages.BAD_BODY)
    for name in body:
        if name not in FIELDS:
            raise HTTPException(400, messages.UNKNOWN_FIELD.format(name=name[:40]))
    return body


def _request_limits(settings: Settings, given: Any) -> Limits:
    """The agent's limits lowered by the request's; a request can never raise them."""
    if given is None:
        given = {}
    if not isinstance(given, dict) or any(k not in LIMIT_KEYS for k in given):
        raise HTTPException(400, messages.BAD_LIMITS)
    for name, value in given.items():
        # a float is finite here (the body refuses others); a huge int is simply too high
        if not isinstance(value, int | float) or isinstance(value, bool):
            raise HTTPException(400, messages.LIMIT_NOT_NUMBER.format(name=name))
    try:
        limits = settings.task.limits.lowered(given)
        limits.check_ceiling()  # cut to whole seconds or calls, a limit may reach zero
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    return limits


async def _check(request: Request, settings: Settings, body: dict[str, Any]) -> None:
    shape = settings.task.shape
    if shape == "research":
        if "items" in body:
            raise HTTPException(400, messages.NO_ITEMS)
        if not isinstance(body.get("input"), str) or not body["input"].strip():
            raise HTTPException(400, messages.NEEDS_INPUT)
    else:
        if "input" in body or "items" not in body:
            raise HTTPException(400, messages.NEEDS_ITEMS)
        try:
            check_items(body["items"])
        except InvalidInput as e:
            raise HTTPException(400, str(e)) from None
    if body.get("instruction") is not None and not isinstance(body["instruction"], str):
        raise HTTPException(400, messages.BAD_INSTRUCTION)
    if body.get("webhook_url") is not None:
        try:
            await webhooks.check_destination(
                body["webhook_url"], request.app.state.durable.webhook_resolver
            )
        except webhooks.BadWebhookUrl as e:
            raise HTTPException(400, str(e)) from None
        if not settings.webhook_secret:
            raise HTTPException(400, messages.NO_WEBHOOK_SECRET)


# ---- routes


@router.post("/v1/tasks")
async def create_task(request: Request) -> JSONResponse:
    settings, store, durable = _state(request)
    if durable.draining:
        raise HTTPException(503, messages.DRAINING)
    key = request.headers.get("idempotency-key") or None
    if key is not None and len(key) > MAX_KEY:
        raise HTTPException(400, messages.BAD_IDEMPOTENCY_KEY)
    body = await _body(request)
    await _check(request, settings, body)
    limits = _request_limits(settings, body.get("limits"))
    cap = getattr(request.app.state, "queue_cap", QUEUE_CAP)
    if (key is None or not await store.has_key(key)) and await store.count("queued") >= cap:
        raise HTTPException(429, messages.TOO_MANY_QUEUED)
    try:
        task, created = await store.create(
            input=body.get("input"),
            items=body.get("items"),
            instruction=body.get("instruction"),
            limits=body.get("limits") or {},
            webhook_url=body.get("webhook_url"),
            idempotency_key=key,
            plan_snapshot=settings.plan_snapshot(limits),
        )
    except IdempotencyConflict as e:
        raise HTTPException(409, str(e)) from None
    if created:
        try:
            await durable.start(task.id, WORKFLOWS[task.shape])
        except Draining:  # the row stays queued: the next start runs it (start_orphans)
            raise HTTPException(503, messages.DRAINING) from None
        task = await _found(store, task.id)
    return JSONResponse(await task_json(store, task), status_code=202 if created else 200)


@router.get("/v1/tasks")
async def list_tasks(
    request: Request, status: str | None = None, cursor: str | None = None, limit: str = "20"
) -> dict[str, Any]:
    _, store, _ = _state(request)
    if status and status not in STATUSES:
        raise HTTPException(400, messages.BAD_STATUS.format(statuses=", ".join(STATUSES)))
    tasks, next_cursor = await store.page(status or None, _page_limit(limit), _cursor(cursor))
    return {"tasks": [await task_json(store, t) for t in tasks], "next_cursor": next_cursor}


@router.get("/v1/tasks/{task_id}")
async def get_task(request: Request, task_id: str) -> dict[str, Any]:
    _, store, _ = _state(request)
    return await task_json(store, await _found(store, task_id))


@router.get("/v1/tasks/{task_id}/items")
async def list_items(
    request: Request, task_id: str, cursor: str | None = None, limit: str = "20"
) -> dict[str, Any]:
    _, store, _ = _state(request)
    await _found(store, task_id)
    items, next_cursor = await store.items_page(task_id, _cursor(cursor), _page_limit(limit))
    return {
        "items": [
            {
                "index": i.index,
                "status": i.status,
                "input": i.input,
                "result": i.result,
                "error": i.error,
                "usage": i.usage,
            }
            for i in items
        ],
        "next_cursor": next_cursor,
    }


@router.post("/v1/tasks/{task_id}/cancel")
async def cancel_task(request: Request, task_id: str) -> dict[str, Any]:
    """Idempotent. The task ends `cancelled` at once; its workflow stops at its next step
    (each step checks the status first, so a queued task never starts). A research task's
    running step is also interrupted. A batch's parent is left to sweep its items and
    write the result; its running items skip themselves at their next step.
    Asked again (or after a stop between the status and its event), it writes whatever
    of the ending is missing: the final `status` event, a never-started batch's items."""
    _, store, durable = _state(request)
    task = await _found(store, task_id)
    changed = task.status not in TERMINAL and await store.set_status(
        task_id, "cancelled", error=messages.CANCELLED
    )
    task = await _found(store, task_id)
    if task.status == "cancelled":
        data = {"status": "cancelled", "error": task.error or messages.CANCELLED}
        await store.append_event(task_id, "status", data, key="status:end")
        if task.shape == "batch" and task.started_at is None:
            await store.end_batch_items(task_id)  # its workflow stops before batch_end
        if changed and task.shape != "batch":
            await durable.cancel(task_id)
        await durable.start_webhook(task_id, "cancelled")
        task = await _found(store, task_id)
    return await task_json(store, task)


@router.post("/v1/runs")
async def runs() -> None:
    raise HTTPException(400, messages.USE_TASKS)


def _page_limit(value: str) -> int:
    try:
        n = int(value)
    except ValueError:
        n = 0
    if not 1 <= n <= 100:
        raise HTTPException(400, messages.BAD_PAGE_LIMIT)
    return n


def _cursor(value: str | None) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except ValueError:
        raise HTTPException(400, messages.BAD_CURSOR) from None


# ---- startup


async def start_orphans(store: TaskStore, durable: Durable, settings: Settings) -> int:
    """Start the queued tasks that have no workflow (the agent stopped between storing
    the task and queueing it: spec R10). A task past its 24 hours, or of another shape
    than this build's, ends `interrupted`. Returns how many were started."""
    started = 0
    for task in await store.unfinished():
        if task.status != "queued" or task.workflow_id:
            continue
        if expired(task.created_at, durable.now()):
            await durable.interrupt(task, messages.EXPIRED)
            continue
        if task.shape != settings.task.shape:
            await durable.interrupt(task, messages.INTERRUPTED_UPDATE)
            continue
        await durable.start(task.id, WORKFLOWS[task.shape])
        started += 1
    return started
