"""The REST tasks API (spec §6.6), behind the agent API key like every route.

Test hooks live on `app.state`: `queue_cap` (default 100) and, for events_api.py, `keepalive_s` and
`poll_s`.
"""

import json
import math
from collections.abc import Awaitable
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from . import messages, tasks_service
from .durable import Durable
from .limits import expired
from .settings import Settings
from .tasks_service import QUEUE_CAP, WORKFLOWS, TaskError, found, task_json
from .taskstore import TERMINAL, Task, TaskStore

__all__ = ["QUEUE_CAP", "WORKFLOWS", "router", "start_orphans", "task_json"]

MAX_BODY = 2 * 1024 * 1024 + 64 * 1024  # a batch's 2 MB of items, plus the rest
FIELDS = frozenset({"input", "items", "instruction", "limits", "webhook_url"})
STATUSES = ("queued", "running", *TERMINAL)

router = APIRouter()


def _state(request: Request) -> tuple[Settings, TaskStore, Durable]:
    s = request.app.state
    return s.settings, s.store, s.durable


async def _ok[T](call: Awaitable[T]) -> T:
    """The service's answer; its refusals become the HTTP error."""
    try:
        return await call
    except TaskError as e:
        raise HTTPException(e.status, e.message) from None


async def _found(store: TaskStore, task_id: str) -> Task:
    return await _ok(found(store, task_id))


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


# ---- routes


@router.post("/v1/tasks")
async def create_task(request: Request) -> JSONResponse:
    _, store, durable = _state(request)
    if durable.draining:  # before reading the body
        raise HTTPException(503, messages.DRAINING)
    key = request.headers.get("idempotency-key") or None
    if key is not None and len(key) > tasks_service.MAX_KEY:
        raise HTTPException(400, messages.BAD_IDEMPOTENCY_KEY)
    body = await _body(request)
    task, created = await _ok(tasks_service.create_task(request.app.state, body, key))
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
    """Idempotent: see `tasks_service.cancel_task`."""
    task = await _ok(tasks_service.cancel_task(request.app.state, task_id))
    return await task_json(request.app.state.store, task)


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
