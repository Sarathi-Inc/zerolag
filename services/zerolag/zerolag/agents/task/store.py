"""Task agents' tasks and everything that hangs off them, in Zerolag's Postgres.

A port of the task template's `taskstore.TaskStore` (same methods, names and return shapes)
on the `native_task*` tables. A `TaskStore` is bound to one `AgentScope`: every query is
filtered by it and every new task is stamped with it (and with the build and runtime that
made it), so a Try or check task never shows up in the deployed agent's list. Children rows
point at the task's surrogate `seq`; they are reached only through a task in scope. Large
data (transcripts, notes, item results) lives here, never in the durable-execution journal.
The schema belongs to Alembic.
"""

import json
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import ScalarSelect, delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from zerolag.agents.models import (
    NativeTask,
    NativeTaskEvent,
    NativeTaskItem,
    NativeTaskNote,
    NativeTaskTurn,
    NativeWebhookDelivery,
)
from zerolag.agents.scope import AgentScope
from zerolag.agents.task import messages
from zerolag.agents.version import RUNTIME_VERSION

# The template's names for the rows, so the ported runtime reads the same.
Task = NativeTask
TaskEvent = NativeTaskEvent
TaskItem = NativeTaskItem
TaskTurn = NativeTaskTurn
TaskNote = NativeTaskNote
WebhookDelivery = NativeWebhookDelivery

TERMINAL = ("succeeded", "failed", "cancelled", "stopped", "interrupted")
ITEM_DONE = ("succeeded", "failed", "skipped")  # an item's final statuses
MAX_NOTE_CHARS = 2000
MAX_NOTES = 200
END_KEY = "status:end"  # the key of a task's final event: nothing is stored after it
NO_TASK = "That task doesn't exist."


class _EndedError(Exception):
    """Inside append_event: the task already has its final event (never leaves the store)."""


class _KeyUsedError(Exception):
    """Inside append_event: the key is already on the task (never leaves the store)."""

    def __init__(self, seq: int) -> None:
        self.seq = seq


class IdempotencyConflict(Exception):
    """The Idempotency-Key was used before, for a different task."""

    def __init__(self) -> None:
        super().__init__(messages.IDEMPOTENCY_CONFLICT)


class NoteLimit(Exception):
    """The task already has the most notes it may have."""

    def __init__(self) -> None:
        super().__init__(messages.NOTE_LIMIT)


def _now() -> datetime:
    return datetime.now(UTC)


def _utc(t: datetime) -> datetime:
    return t if t.tzinfo else t.replace(tzinfo=UTC)


@dataclass(frozen=True)
class TaskUsage:
    tokens_in: int
    tokens_out: int
    cost_usd: float
    tool_calls: int
    running_s: float


def _same(a: Any, b: Any) -> bool:
    return json.loads(json.dumps(a)) == json.loads(json.dumps(b))


def _scoped(scope: AgentScope) -> list[Any]:
    return [
        NativeTask.project_id == scope.project_id,
        NativeTask.env == scope.env,
        NativeTask.session == scope.session,
    ]


class TaskStore:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        scope: AgentScope,
        build_id: str | None = None,
    ) -> None:
        self.sessions = sessions
        self.scope = scope
        self.build_id = build_id

    def _in_scope(self) -> list[Any]:
        return _scoped(self.scope)

    def _task(self, task_id: str) -> list[Any]:
        """The where clause for the task with this id, in scope."""
        return [*self._in_scope(), Task.id == task_id]

    def _pk(self, task_id: str) -> ScalarSelect[int]:
        """The task's `seq` (what its children point at), as a subquery: NULL, so nothing
        matches, for a task outside the scope."""
        return select(Task.seq).where(*self._task(task_id)).scalar_subquery()

    async def _pk_of(self, s: AsyncSession, task_id: str) -> int:
        pk = (await s.execute(select(Task.seq).where(*self._task(task_id)))).scalar_one_or_none()
        if pk is None:
            raise LookupError(NO_TASK)
        return pk

    # ---- tasks

    async def create(
        self,
        input: Any,
        items: list[Any] | None,
        instruction: str | None,
        limits: dict[str, Any],
        webhook_url: str | None,
        idempotency_key: str | None,
        plan_snapshot: dict[str, Any],
    ) -> tuple[Task, bool]:
        """A new queued task, and True; or, for a repeated `idempotency_key` with an equal
        body, the existing task and False. A different body raises IdempotencyConflict."""
        body = {
            "input": input,
            "items": items,
            "instruction": instruction,
            "limits": limits,
            "webhook_url": webhook_url,
        }
        if idempotency_key and (found := await self._same_key(idempotency_key, body)):
            return found, False
        task = Task(
            project_id=self.scope.project_id,
            env=self.scope.env,
            session=self.scope.session,
            id="task_" + uuid.uuid4().hex,
            shape="batch" if items is not None else "research",
            input=input,
            instruction=instruction,
            limits=limits,
            webhook_url=webhook_url,
            idempotency_key=idempotency_key or None,
            plan_snapshot=plan_snapshot,
            build_id=self.build_id,
            runtime_version=RUNTIME_VERSION,
        )
        try:
            async with self.sessions.begin() as s:
                s.add(task)
                await s.flush()
                for i, item in enumerate(items or []):
                    s.add(TaskItem(task_pk=task.seq, index=i, input=item))
        except IntegrityError:
            if idempotency_key and (found := await self._same_key(idempotency_key, body)):
                return found, False  # another request with the key got there first
            raise
        return task, True

    async def _same_key(self, key: str, body: dict[str, Any]) -> Task | None:
        async with self.sessions() as s:
            old = (
                await s.execute(select(Task).where(*self._in_scope(), Task.idempotency_key == key))
            ).scalar_one_or_none()
            if old is None:
                return None
            stored = (
                await s.execute(
                    select(TaskItem.input)
                    .where(TaskItem.task_pk == old.seq)
                    .order_by(TaskItem.index)
                )
            ).scalars()
            old_items = list(stored) if old.shape == "batch" else None
        have = {
            "input": old.input,
            "items": old_items,
            "instruction": old.instruction,
            "limits": old.limits,
            "webhook_url": old.webhook_url,
        }
        if not _same(have, body):
            raise IdempotencyConflict
        return old

    async def has_key(self, idempotency_key: str) -> bool:
        """True when a task was already created with this Idempotency-Key."""
        async with self.sessions() as s:
            q = select(Task.id).where(*self._in_scope(), Task.idempotency_key == idempotency_key)
            return (await s.execute(q)).first() is not None

    async def get(self, task_id: str) -> Task | None:
        async with self.sessions() as s:
            return (await s.execute(select(Task).where(*self._task(task_id)))).scalar_one_or_none()

    async def page(
        self, status: str | Sequence[str] | None, limit: int, cursor: int | None
    ) -> tuple[list[Task], int | None]:
        """Newest first, with that status (or any of those). The cursor is the `seq` of the
        last task on the previous page."""
        query = select(Task).where(*self._in_scope()).order_by(Task.seq.desc()).limit(limit + 1)
        if isinstance(status, str):
            query = query.where(Task.status == status)
        elif status:
            query = query.where(Task.status.in_(list(status)))
        if cursor is not None:
            query = query.where(Task.seq < cursor)
        async with self.sessions() as s:
            rows = list((await s.execute(query)).scalars())
        more = len(rows) > limit
        rows = rows[:limit]
        return rows, (rows[-1].seq if more and rows else None)

    async def count(self, status: str | None = None) -> int:
        query = select(func.count()).select_from(Task).where(*self._in_scope())
        if status:
            query = query.where(Task.status == status)
        async with self.sessions() as s:
            return (await s.execute(query)).scalar_one()

    async def unfinished(self) -> list[Task]:
        """Every task not in a terminal status, oldest first."""
        async with self.sessions() as s:
            q = (
                select(Task)
                .where(*self._in_scope(), Task.status.notin_(TERMINAL))
                .order_by(Task.seq)
            )
            return list((await s.execute(q)).scalars())

    async def ended_without_delivery(self, since: datetime) -> list[Task]:
        """Tasks with a webhook URL that ended at or after `since` and have no delivery
        attempt recorded."""
        async with self.sessions() as s:
            q = (
                select(Task)
                .where(
                    *self._in_scope(),
                    Task.status.in_(TERMINAL),
                    Task.webhook_url.is_not(None),
                    Task.finished_at >= since,
                    Task.seq.notin_(select(WebhookDelivery.task_pk)),
                )
                .order_by(Task.seq)
            )
            return list((await s.execute(q)).scalars())

    async def set_workflow(self, task_id: str, workflow_id: str, app_version: str) -> None:
        """The durable workflow now running the task, and the version it runs on."""
        async with self.sessions.begin() as s:
            await s.execute(
                update(Task)
                .where(*self._task(task_id))
                .values(workflow_id=workflow_id, app_version=app_version)
            )

    async def set_status(
        self, task_id: str, status: str, *, error: str | None = None, result: Any = None
    ) -> bool:
        """Terminal statuses are final: any status set on a finished task is ignored.
        True when the task changed, False when it was ignored."""
        values: dict[str, Any] = {"status": status}
        if status == "running":
            values["started_at"] = func.coalesce(Task.started_at, _now())
        if status in TERMINAL:
            values["finished_at"] = _now()
        if error is not None:
            values["error"] = error
        if result is not None:
            values["result"] = result
        async with self.sessions.begin() as s:
            res = await s.execute(
                update(Task)
                .where(*self._task(task_id), Task.status.notin_(TERMINAL))
                .values(values)
            )
            return res.rowcount > 0

    async def set_webhook_url(self, task_id: str, url: str | None) -> None:
        async with self.sessions.begin() as s:
            await s.execute(update(Task).where(*self._task(task_id)).values(webhook_url=url))

    async def set_result(self, task_id: str, result: Any) -> None:
        """Set the task's result, also once it has ended (a batch's item counts, written
        after a cancel or a stop decided elsewhere)."""
        async with self.sessions.begin() as s:
            await s.execute(update(Task).where(*self._task(task_id)).values(result=result))

    async def add_usage(
        self,
        task_id: str,
        *,
        tokens_in: int,
        tokens_out: int,
        cost_usd: float,
        tool_calls: int,
        running_s: float,
        window: tuple[float, float] | None = None,
    ) -> TaskUsage:
        """Add to the task's totals; returns the new totals. With a `window` (a step's
        start and end, epoch seconds) the running time added is the part of it after the
        time already counted, so steps that ran at once count their overlap once
        (`running_s` is then ignored)."""
        values: dict[str, Any] = {
            "tokens_in": Task.tokens_in + tokens_in,
            "tokens_out": Task.tokens_out + tokens_out,
            "cost_usd": Task.cost_usd + cost_usd,
            "tool_calls": Task.tool_calls + tool_calls,
            "running_s": Task.running_s + running_s,
        }
        if window is not None:
            until = func.coalesce(Task.counted_until, 0.0)
            start, end = window
            values["running_s"] = Task.running_s + func.greatest(
                0.0, end - func.greatest(start, until)
            )
            values["counted_until"] = func.greatest(until, end)
        async with self.sessions.begin() as s:
            q = (
                update(Task)
                .where(*self._task(task_id))
                .values(values)
                .returning(
                    Task.tokens_in, Task.tokens_out, Task.cost_usd, Task.tool_calls, Task.running_s
                )
            )
            row = (await s.execute(q)).one()
        return TaskUsage(*row)

    # ---- events

    async def append_event(
        self, task_id: str, type: str, data: Any, *, key: str | None = None
    ) -> int | None:
        """Add an event; returns its per-task `seq` (1, 2, 3, ...: no gaps). The number comes
        from the task's own counter, bumped in the insert's transaction: the bump locks the
        task row, so writers queue on it. With a `key` already used on this task (a step run
        again after a crash), nothing is written and the first event's `seq` comes back.

        `status:end` is always a task's last event: once it is stored, any other event is
        refused (checked under the same lock as the insert) and None comes back."""
        if key and (seq := await self._event_seq(task_id, key)) is not None:
            return seq
        try:
            async with self.sessions.begin() as s:
                bump = (
                    update(Task)
                    .where(*self._task(task_id))
                    .values(event_seq=Task.event_seq + 1)
                    .returning(Task.event_seq, Task.seq)
                )
                row = (await s.execute(bump)).one_or_none()
                if row is None:
                    raise LookupError(NO_TASK)
                seq, pk = row
                if key:
                    q = select(TaskEvent.seq).where(TaskEvent.task_pk == pk, TaskEvent.key == key)
                    if (used := (await s.execute(q)).scalar_one_or_none()) is not None:
                        raise _KeyUsedError(used)  # rolls the counter bump back too
                ended = select(TaskEvent.seq).where(
                    TaskEvent.task_pk == pk, TaskEvent.key == END_KEY
                )
                if (await s.execute(ended)).first() is not None:
                    raise _EndedError  # rolls the counter bump back too
                s.add(TaskEvent(task_pk=pk, seq=seq, type=type, key=key, data=data))
        except _KeyUsedError as e:
            return e.seq  # the same step wrote it a moment before
        except _EndedError:
            return None
        except IntegrityError:
            if key and (seq := await self._event_seq(task_id, key)) is not None:
                return seq
            raise
        return seq

    async def event_seq(self, task_id: str, key: str) -> int | None:
        """The `seq` of the task's event with this `key`, or None when there is none."""
        return await self._event_seq(task_id, key)

    async def _event_seq(self, task_id: str, key: str) -> int | None:
        async with self.sessions() as s:
            q = select(TaskEvent.seq).where(
                TaskEvent.task_pk == self._pk(task_id), TaskEvent.key == key
            )
            return (await s.execute(q)).scalar_one_or_none()

    async def waited_s(self, task_id: str, now: datetime) -> float:
        """Seconds the task spent waiting for approvals: each wait runs from its `waiting`
        event to its `waited` one (or to `now` while it is still going)."""
        async with self.sessions() as s:
            q = (
                select(TaskEvent.key, TaskEvent.at)
                .where(TaskEvent.task_pk == self._pk(task_id), TaskEvent.type == "waiting")
                .order_by(TaskEvent.seq)
            )
            rows = list((await s.execute(q)).all())
        ends = {k.removesuffix(":waited"): at for k, at in rows if k and k.endswith(":waited")}
        total = 0.0
        for key, at in rows:
            if key and key.endswith(":waiting"):
                end = ends.get(key.removesuffix(":waiting"), now)
                total += max((_utc(end) - _utc(at)).total_seconds(), 0.0)
        return total

    async def events_after(self, task_id: str, seq: int, limit: int = 500) -> list[TaskEvent]:
        async with self.sessions() as s:
            q = (
                select(TaskEvent)
                .where(TaskEvent.task_pk == self._pk(task_id), TaskEvent.seq > seq)
                .order_by(TaskEvent.seq)
                .limit(limit)
            )
            return list((await s.execute(q)).scalars())

    # ---- webhook deliveries

    async def add_delivery(
        self,
        task_id: str,
        event: str,
        webhook_id: str,
        attempt: int,
        status_code: int | None,
        next_at: datetime | None,
    ) -> None:
        """Record one attempt (once: a step run again after a crash adds nothing)."""
        async with self.sessions.begin() as s:
            pk = await self._pk_of(s, task_id)
            q = select(WebhookDelivery.id).where(
                WebhookDelivery.task_pk == pk,
                WebhookDelivery.event == event,
                WebhookDelivery.attempt == attempt,
            )
            if (await s.execute(q)).first() is None:
                s.add(
                    WebhookDelivery(
                        task_pk=pk,
                        event=event,
                        webhook_id=webhook_id,
                        attempt=attempt,
                        status_code=status_code,
                        next_at=next_at,
                    )
                )

    async def deliveries(self, task_id: str) -> list[WebhookDelivery]:
        async with self.sessions() as s:
            q = (
                select(WebhookDelivery)
                .where(WebhookDelivery.task_pk == self._pk(task_id))
                .order_by(WebhookDelivery.id)
            )
            return list((await s.execute(q)).scalars())

    # ---- batch items

    async def put_items(self, task_id: str, items: list[Any]) -> None:
        """Add the items that aren't stored yet (by position)."""
        async with self.sessions.begin() as s:
            pk = await self._pk_of(s, task_id)
            have = set(
                (await s.execute(select(TaskItem.index).where(TaskItem.task_pk == pk)))
                .scalars()
                .all()
            )
            for i, item in enumerate(items):
                if i not in have:
                    s.add(TaskItem(task_pk=pk, index=i, input=item))

    async def item(self, task_id: str, index: int) -> TaskItem | None:
        async with self.sessions() as s:
            q = select(TaskItem).where(
                TaskItem.task_pk == self._pk(task_id), TaskItem.index == index
            )
            return (await s.execute(q)).scalar_one_or_none()

    async def set_item(
        self,
        task_id: str,
        index: int,
        *,
        status: str | None = None,
        result: Any = None,
        error: str | None = None,
        usage: Any = None,
    ) -> bool:
        """An item's final statuses (succeeded, failed, skipped) are final: a change to a
        finished item is ignored. True when the item changed."""
        values = {
            k: v
            for k, v in {"status": status, "result": result, "error": error, "usage": usage}.items()
            if v is not None
        }
        if not values:
            return False
        async with self.sessions.begin() as s:
            res = await s.execute(
                update(TaskItem)
                .where(
                    TaskItem.task_pk == self._pk(task_id),
                    TaskItem.index == index,
                    TaskItem.status.notin_(ITEM_DONE),
                )
                .values(values)
            )
            return res.rowcount > 0

    async def add_item_usage(self, task_id: str, index: int, **deltas: float) -> dict[str, float]:
        """Add to an item's own usage (`cost_usd`, `tool_calls`, `running_s`, ...); returns
        the new totals. An item's steps run one at a time, so read-then-write is safe."""
        async with self.sessions.begin() as s:
            q = select(TaskItem).where(
                TaskItem.task_pk == self._pk(task_id), TaskItem.index == index
            )
            item = (await s.execute(q)).scalar_one()
            usage = dict(item.usage or {})
            for k, v in deltas.items():
                usage[k] = usage.get(k, 0) + v
            item.usage = usage
        return usage

    async def skip_unfinished_items(self, task_id: str) -> int:
        """Every item not finished yet becomes `skipped`; returns how many."""
        return await self.end_unfinished_items(task_id, "skipped")

    async def end_unfinished_items(
        self, task_id: str, status: str, error: str | None = None
    ) -> int:
        """Every item not finished yet gets this final status (and error); returns how
        many."""
        values: dict[str, Any] = {"status": status} | ({"error": error} if error else {})
        async with self.sessions.begin() as s:
            res = await s.execute(
                update(TaskItem)
                .where(TaskItem.task_pk == self._pk(task_id), TaskItem.status.notin_(ITEM_DONE))
                .values(values)
            )
            return res.rowcount

    async def batch_result(self, task_id: str) -> dict[str, Any]:
        """A batch task's result: how many items ended how, and each failed item's
        sentence. The items' own results are read page by page (`items_page`)."""
        counts = await self.item_counts(task_id)
        return {
            "items": sum(counts.values()),
            "succeeded": counts.get("succeeded", 0),
            "failed": await self.failed_items(task_id),
            "skipped": counts.get("skipped", 0),
        }

    async def has_unfinished_items(self, task_id: str) -> bool:
        """True when any of the task's items hasn't reached a final status."""
        async with self.sessions() as s:
            q = select(TaskItem.index).where(
                TaskItem.task_pk == self._pk(task_id), TaskItem.status.notin_(ITEM_DONE)
            )
            return (await s.execute(q.limit(1))).first() is not None

    async def ended_batches_with_unfinished_items(self) -> list[Task]:
        """Batch tasks that have ended while some of their items haven't (the workflow that
        would have settled them was stopped first), oldest first."""
        open_items = select(TaskItem.task_pk).where(TaskItem.status.notin_(ITEM_DONE))
        async with self.sessions() as s:
            q = (
                select(Task)
                .where(
                    *self._in_scope(),
                    Task.status.in_(TERMINAL),
                    Task.shape == "batch",
                    Task.seq.in_(open_items),
                )
                .order_by(Task.seq)
            )
            return list((await s.execute(q)).scalars())

    async def end_batch_items(self, task_id: str) -> None:
        """A batch task ended from outside its workflow (recover): its unfinished items
        become `skipped`, and its result says how the items ended."""
        await self.skip_unfinished_items(task_id)
        await self.set_result(task_id, await self.batch_result(task_id))

    async def item_counts(self, task_id: str) -> dict[str, int]:
        """How many of the task's items are in each status."""
        async with self.sessions() as s:
            q = (
                select(TaskItem.status, func.count())
                .where(TaskItem.task_pk == self._pk(task_id))
                .group_by(TaskItem.status)
            )
            return {status: n for status, n in (await s.execute(q)).all()}

    async def failed_items(self, task_id: str) -> list[dict[str, Any]]:
        """`{index, error}` for every failed item, in order."""
        async with self.sessions() as s:
            q = (
                select(TaskItem.index, TaskItem.error)
                .where(TaskItem.task_pk == self._pk(task_id), TaskItem.status == "failed")
                .order_by(TaskItem.index)
            )
            return [{"index": i, "error": e} for i, e in (await s.execute(q)).all()]

    async def item_results(self, task_id: str, max_chars: int) -> list[dict[str, Any]]:
        """`{index, status, result | error}` for the items, in order, while their JSON fits
        in `max_chars` (for the batch's summary)."""
        out: list[dict[str, Any]] = []
        size = 0
        async with self.sessions() as s:
            q = (
                select(TaskItem)
                .where(TaskItem.task_pk == self._pk(task_id))
                .order_by(TaskItem.index)
            )
            for item in (await s.execute(q)).scalars():
                row: dict[str, Any] = {"index": item.index, "status": item.status}
                row |= {"error": item.error} if item.error else {"result": item.result}
                size += len(json.dumps(row, ensure_ascii=False))
                if size > max_chars:
                    break
                out.append(row)
        return out

    async def items_page(
        self, task_id: str, cursor: int | None, limit: int
    ) -> tuple[list[TaskItem], int | None]:
        """In order. The cursor is the `index` of the last item on the previous page."""
        query = (
            select(TaskItem)
            .where(TaskItem.task_pk == self._pk(task_id))
            .order_by(TaskItem.index)
            .limit(limit + 1)
        )
        if cursor is not None:
            query = query.where(TaskItem.index > cursor)
        async with self.sessions() as s:
            rows = list((await s.execute(query)).scalars())
        more = len(rows) > limit
        rows = rows[:limit]
        return rows, (rows[-1].index if more and rows else None)

    # ---- turns, plan and notes

    async def save_turn(self, task_id: str, step_key: str, messages: Any) -> int:
        """Store a model turn; saving the same `step_key` again (a replayed step) returns
        the first one's ID."""
        try:
            async with self.sessions.begin() as s:
                pk = await self._pk_of(s, task_id)
                turn = TaskTurn(task_pk=pk, step_key=step_key, messages=messages)
                s.add(turn)
                await s.flush()
                return turn.id
        except IntegrityError:
            async with self.sessions() as s:
                q = select(TaskTurn.id).where(
                    TaskTurn.task_pk == self._pk(task_id), TaskTurn.step_key == step_key
                )
                return (await s.execute(q)).scalar_one()

    async def update_turn(self, task_id: str, step_key: str, messages: Any) -> None:
        """Replace the record saved under `step_key` (a tool exchange that waited for an
        approval gets its final result)."""
        async with self.sessions.begin() as s:
            await s.execute(
                update(TaskTurn)
                .where(TaskTurn.task_pk == self._pk(task_id), TaskTurn.step_key == step_key)
                .values(messages=messages)
            )

    async def turn(self, turn_id: int) -> TaskTurn | None:
        """The turn with this ID, when its task is in scope."""
        in_scope = select(Task.seq).where(*self._in_scope())
        async with self.sessions() as s:
            q = select(TaskTurn).where(TaskTurn.id == turn_id, TaskTurn.task_pk.in_(in_scope))
            return (await s.execute(q)).scalar_one_or_none()

    async def find_turn(self, task_id: str, step_key: str) -> TaskTurn | None:
        """The turn saved under `step_key` (by an earlier run of that step), if any."""
        async with self.sessions() as s:
            q = select(TaskTurn).where(
                TaskTurn.task_pk == self._pk(task_id), TaskTurn.step_key == step_key
            )
            return (await s.execute(q)).scalar_one_or_none()

    async def turns(self, task_id: str, last_n: int) -> list[TaskTurn]:
        """The last `last_n` turns, oldest first."""
        async with self.sessions() as s:
            q = (
                select(TaskTurn)
                .where(TaskTurn.task_pk == self._pk(task_id))
                .order_by(TaskTurn.id.desc())
                .limit(last_n)
            )
            return list(reversed(list((await s.execute(q)).scalars())))

    async def exchanges(self, task_id: str, prefix: str, full: int) -> list[dict[str, Any]]:
        """The tool exchanges saved under step keys starting with `prefix`, oldest first:
        the newest `full` as saved, the older ones as `{tool_use: {name, input}, ok}` (their
        results are never loaded)."""
        msgs = TaskTurn.messages
        where = (
            TaskTurn.task_pk == self._pk(task_id),
            TaskTurn.step_key.like(prefix + "%"),
            msgs["kind"].as_string() == "tool",
        )
        async with self.sessions() as s:
            q = select(TaskTurn.id, msgs).where(*where).order_by(TaskTurn.id.desc()).limit(full)
            newest = list(reversed((await s.execute(q)).all()))
            if not newest:
                return []
            q = (
                select(
                    msgs[("tool_use", "name")].as_string(),
                    msgs[("tool_use", "input")].as_json(),
                    msgs["ok"].as_boolean(),
                )
                .where(*where, TaskTurn.id < newest[0][0])
                .order_by(TaskTurn.id)
            )
            older = [
                {"tool_use": {"name": name, "input": input}, "ok": bool(ok)}
                for name, input, ok in (await s.execute(q)).all()
            ]
        return older + [m for _, m in newest]

    async def skill_calls(self, task_id: str, prefix: str) -> int:
        """How many `use_skill` / `skill_file` calls the tool exchanges saved under step keys
        starting with `prefix` hold (a research task's, or one batch item's)."""
        msgs = TaskTurn.messages
        async with self.sessions() as s:
            q = select(func.count()).where(
                TaskTurn.task_pk == self._pk(task_id),
                TaskTurn.step_key.like(prefix + "%"),
                msgs["kind"].as_string() == "tool",
                msgs[("tool_use", "name")].as_string().in_(("use_skill", "skill_file")),
            )
            return int((await s.execute(q)).scalar_one())

    async def set_plan(self, task_id: str, items: list[dict[str, Any]]) -> None:
        """Replace the plan: to-do items `{text, status}`."""
        async with self.sessions.begin() as s:
            pk = await self._pk_of(s, task_id)
            await s.execute(delete(TaskNote).where(TaskNote.task_pk == pk, TaskNote.kind == "plan"))
            for item in items:
                s.add(
                    TaskNote(
                        task_pk=pk,
                        kind="plan",
                        text=str(item["text"]),
                        status=str(item.get("status", "todo")),
                    )
                )

    async def plan(self, task_id: str) -> list[dict[str, Any]]:
        async with self.sessions() as s:
            q = (
                select(TaskNote)
                .where(TaskNote.task_pk == self._pk(task_id), TaskNote.kind == "plan")
                .order_by(TaskNote.id)
            )
            return [{"text": n.text, "status": n.status} for n in (await s.execute(q)).scalars()]

    async def add_note(self, task_id: str, text: str, sources: list[str]) -> int:
        """Add a note (cut to 2,000 characters); the 201st raises NoteLimit."""
        async with self.sessions.begin() as s:
            pk = await self._pk_of(s, task_id)
            q = select(func.count()).where(TaskNote.task_pk == pk, TaskNote.kind == "note")
            if (await s.execute(q)).scalar_one() >= MAX_NOTES:
                raise NoteLimit
            note = TaskNote(
                task_pk=pk, kind="note", text=text[:MAX_NOTE_CHARS], sources=list(sources)
            )
            s.add(note)
            await s.flush()
            return note.id

    async def notes(self, task_id: str) -> list[TaskNote]:
        async with self.sessions() as s:
            q = (
                select(TaskNote)
                .where(TaskNote.task_pk == self._pk(task_id), TaskNote.kind == "note")
                .order_by(TaskNote.id)
            )
            return list((await s.execute(q)).scalars())


async def delete_task_scope(sessions: async_sessionmaker[AsyncSession], scope: AgentScope) -> None:
    """Remove every task of a preview or check scope, and (by cascade) everything that hangs
    off them. The deployed scope is never removed this way."""
    if scope.env == "deployed":
        raise ValueError("The deployed agent's data is never deleted as a scope.")
    async with sessions.begin() as s:
        await s.execute(delete(Task).where(*_scoped(scope)))


async def delete_task_env(sessions: async_sessionmaker[AsyncSession], env: str) -> None:
    """Remove every task of every scope in a `preview` or `check` environment, and (by
    cascade) everything that hangs off them: on startup, as no Try session or build check
    survives a restart. The deployed environment is never removed this way."""
    if env == "deployed":
        raise ValueError("The deployed agent's data is never deleted as a scope.")
    async with sessions.begin() as s:
        await s.execute(delete(Task).where(Task.env == env))
