"""The task operations every surface shares (REST, MCP, A2A): create with validation,
idempotency, the queue cap and the webhook check; cancel; the task as JSON; and the task's
events as an async iterator. A failure raises `TaskError` (an HTTP status and a plain
sentence); each surface shows it its own way.

`state` is the app's `app.state`: `settings`, `store`, `durable`, and the test hooks
`queue_cap` (default 100), `keepalive_s` and `poll_s`.
"""

import asyncio
from collections.abc import AsyncIterator
from typing import Any

from . import messages, webhooks
from .batch_input import InvalidInput, check_items
from .durable import Draining
from .limits import Limits
from .settings import Settings
from .taskstore import TERMINAL, IdempotencyConflict, Task, TaskEvent, TaskStore

QUEUE_CAP = 100  # queued tasks at most (spec §6.6)
MAX_KEY = 255
MAX_TEXT = 2 * 1024 * 1024  # bytes of an input or an instruction, on every surface
LIMIT_KEYS = ("time_minutes", "tool_calls", "cost_usd")
WORKFLOWS = {"research": "research_task", "batch": "batch_task"}
KEEPALIVE_S = 15.0
POLL_S = 0.5
PAGE = 500
HIDDEN = frozenset({"marker"})  # the unknown-outcome guard's bookkeeping: never shown


class TaskError(Exception):
    """A request the agent refuses: `status` is the HTTP status, the message a plain sentence."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status, self.message = status, message


async def found(store: TaskStore, task_id: str) -> Task:
    task = await store.get(task_id)
    if task is None:
        raise TaskError(404, messages.TASK_NOT_FOUND)
    return task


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


# ---- the request


def request_limits(settings: Settings, given: Any) -> Limits:
    """The agent's limits lowered by the request's; a request can never raise them."""
    if given is None:
        given = {}
    if not isinstance(given, dict) or any(k not in LIMIT_KEYS for k in given):
        raise TaskError(400, messages.BAD_LIMITS)
    for name, value in given.items():
        # a float is finite here (the body refuses others); a huge int is simply too high
        if not isinstance(value, int | float) or isinstance(value, bool):
            raise TaskError(400, messages.LIMIT_NOT_NUMBER.format(name=name))
    try:
        limits = settings.task.limits.lowered(given)
        limits.check_ceiling()  # cut to whole seconds or calls, a limit may reach zero
    except ValueError as e:
        raise TaskError(400, str(e)) from None
    return limits


async def check_body(state: Any, body: dict[str, Any]) -> None:
    settings: Settings = state.settings
    shape = settings.task.shape
    if shape == "research":
        if "items" in body:
            raise TaskError(400, messages.NO_ITEMS)
        if not isinstance(body.get("input"), str) or not body["input"].strip():
            raise TaskError(400, messages.NEEDS_INPUT)
    else:
        if "input" in body or "items" not in body:
            raise TaskError(400, messages.NEEDS_ITEMS)
        try:
            check_items(body["items"])
        except InvalidInput as e:
            raise TaskError(400, str(e)) from None
    if body.get("instruction") is not None and not isinstance(body["instruction"], str):
        raise TaskError(400, messages.BAD_INSTRUCTION)
    for name in ("input", "instruction"):  # a batch's items have their own bounds
        text = body.get(name)
        if isinstance(text, str) and len(text) > MAX_TEXT // 4 and len(text.encode()) > MAX_TEXT:
            raise TaskError(400, messages.TEXT_TOO_LARGE)
    if body.get("webhook_url") is not None:
        await check_webhook(state, body["webhook_url"])


async def check_webhook(state: Any, url: Any) -> None:
    """The webhook URL is public https, and the agent has a secret to sign with."""
    try:
        await webhooks.check_destination(url, state.durable.webhook_resolver)
    except webhooks.BadWebhookUrl as e:
        raise TaskError(400, str(e)) from None
    if not state.settings.webhook_secret:
        raise TaskError(400, messages.NO_WEBHOOK_SECRET)


async def set_webhook(state: Any, task_id: str, url: str | None) -> Task:
    """Set (or, with None, remove) the URL of a task that hasn't ended: A2A's push config."""
    task = await found(state.store, task_id)
    if url is not None:
        if task.status in TERMINAL:
            raise TaskError(409, messages.TASK_ENDED)
        await check_webhook(state, url)
    await state.store.set_webhook_url(task_id, url)
    return await found(state.store, task_id)


async def create_task(
    state: Any, body: dict[str, Any], key: str | None = None
) -> tuple[Task, bool]:
    """Validate `body` (`input` or `items`, `instruction`, `limits`, `webhook_url`) and store
    and queue the task. `(task, created)`: `created` is False for an Idempotency-Key replay."""
    settings, store, durable = state.settings, state.store, state.durable
    if durable.draining:
        raise TaskError(503, messages.DRAINING)
    if key is not None and len(key) > MAX_KEY:
        raise TaskError(400, messages.BAD_IDEMPOTENCY_KEY)
    await check_body(state, body)
    limits = request_limits(settings, body.get("limits"))
    cap = getattr(state, "queue_cap", QUEUE_CAP)
    if (key is None or not await store.has_key(key)) and await store.count("queued") >= cap:
        raise TaskError(429, messages.TOO_MANY_QUEUED)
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
        raise TaskError(409, str(e)) from None
    if created:
        try:
            await durable.start(task.id, WORKFLOWS[task.shape])
        except Draining:  # the row stays queued: the next start runs it (start_orphans)
            raise TaskError(503, messages.DRAINING) from None
        task = await found(store, task.id)
    return task, created


async def cancel_task(state: Any, task_id: str) -> Task:
    """Idempotent. The task ends `cancelled` at once; its workflow stops at its next step
    (each step checks the status first, so a queued task never starts). A research task's
    running step is also interrupted. A batch's parent is left to sweep its items and
    write the result; its running items skip themselves at their next step.
    Asked again (or after a stop between the status and its event), it writes whatever
    of the ending is missing: the final `status` event, a never-started batch's items."""
    store, durable = state.store, state.durable
    task = await found(store, task_id)
    changed = task.status not in TERMINAL and await store.set_status(
        task_id, "cancelled", error=messages.CANCELLED
    )
    task = await found(store, task_id)
    if task.status == "cancelled":
        data = {"status": "cancelled", "error": task.error or messages.CANCELLED}
        await store.append_event(task_id, "status", data, key="status:end")
        if task.shape == "batch" and task.started_at is None:
            await store.end_batch_items(task_id)  # its workflow stops before batch_end
        if changed and task.shape != "batch":
            await durable.cancel(task_id)
        await durable.start_webhook(task_id, "cancelled")
        task = await found(store, task_id)
    return task


async def iter_events(state: Any, task_id: str, after: int = 0) -> AsyncIterator[TaskEvent | None]:
    """The task's events after seq `after`, as they are written; `None` is a keep-alive tick
    (after `keepalive_s` without events). Ends after the final `status` event (key
    `status:end`; the status column is set a moment earlier, so it isn't what ends the
    stream), when the agent starts draining (the client reconnects with the last seq), and
    once a poll finds nothing new from a task that had already ended at the poll before
    (its final event was never written: a stop between the status and the event)."""
    store, durable = state.store, state.durable
    keepalive = getattr(state, "keepalive_s", KEEPALIVE_S)
    poll = getattr(state, "poll_s", POLL_S)
    seq = after
    loop = asyncio.get_running_loop()
    last_sent = loop.time()
    ended_before = False  # the task had ended before the last poll
    while not durable.draining:
        task = await store.get(task_id)
        ended = task is None or task.status in TERMINAL
        events = await store.events_after(task_id, seq, PAGE)
        for e in events:
            seq = e.seq
            if e.type in HIDDEN:
                continue
            yield e
            last_sent = loop.time()
            if e.type == "status" and e.key == "status:end":
                return
        if len(events) == PAGE:
            continue
        if not events and ended_before:
            return  # ended a poll ago, and still no final event: it was never written
        ended_before = ended
        if loop.time() - last_sent >= keepalive:
            yield None
            last_sent = loop.time()
        await asyncio.sleep(poll)
