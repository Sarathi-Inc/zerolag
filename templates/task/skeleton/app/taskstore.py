"""Tasks and everything that hangs off them, in the agent's own database.

SQLite by default, Postgres when `DATABASE_URL` says so. Large data (transcripts, notes,
item results) lives here, never in the durable-execution journal.
"""

import json
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Column,
    Connection,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Table,
    Text,
    TypeDecorator,
    UniqueConstraint,
    delete,
    func,
    inspect,
    select,
    text,
    update,
)
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from . import messages

TERMINAL = ("succeeded", "failed", "cancelled", "stopped", "interrupted")
ITEM_DONE = ("succeeded", "failed", "skipped")  # an item's final statuses
MAX_NOTE_CHARS = 2000
MAX_NOTES = 200
END_KEY = "status:end"  # the key of a task's final event: nothing is stored after it


class _EndedError(Exception):
    """Inside append_event: the task already has its final event (never leaves the store)."""


class IdempotencyConflict(Exception):
    """The Idempotency-Key was used before, for a different task."""

    def __init__(self) -> None:
        super().__init__(messages.IDEMPOTENCY_CONFLICT)


class NoteLimit(Exception):
    """The task already has the most notes it may have."""

    def __init__(self) -> None:
        super().__init__(messages.NOTE_LIMIT)


class UTCDateTime(TypeDecorator):
    """A timezone-aware UTC time, also on SQLite (which gives back naive ones)."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_result_value(self, value: datetime | None, dialect: Any) -> datetime | None:
        return value.replace(tzinfo=UTC) if value is not None and value.tzinfo is None else value


def _now() -> datetime:
    return datetime.now(UTC)


def _json() -> JSON:
    return JSON(none_as_null=True)


class Base(DeclarativeBase):
    pass


class Task(Base):
    __tablename__ = "tasks"

    seq: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    id: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    shape: Mapped[str] = mapped_column(String(16))  # research | batch
    status: Mapped[str] = mapped_column(String(16), index=True, default="queued")
    input: Mapped[Any] = mapped_column(_json(), nullable=True)
    instruction: Mapped[str | None] = mapped_column(Text, nullable=True)
    limits: Mapped[Any] = mapped_column(_json(), nullable=True)
    tokens_in: Mapped[int] = mapped_column(Integer, default=0)
    tokens_out: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    tool_calls: Mapped[int] = mapped_column(Integer, default=0)
    running_s: Mapped[float] = mapped_column(Float, default=0.0)  # accumulated running time
    # the end (epoch seconds) of the running time counted so far: steps running at once
    # (batch items) count their overlap once
    counted_until: Mapped[float | None] = mapped_column(Float, nullable=True)
    event_seq: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    result: Mapped[Any] = mapped_column(_json(), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    workflow_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    app_version: Mapped[str | None] = mapped_column(String(200), nullable=True)
    webhook_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(255), unique=True, nullable=True)
    # prompt text, shape, tool names, limits, output schema: taken at creation
    plan_snapshot: Mapped[Any] = mapped_column(_json(), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=_now)
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)


def _utc(t: datetime) -> datetime:
    return t if t.tzinfo else t.replace(tzinfo=UTC)


class TaskEvent(Base):
    __tablename__ = "task_events"
    __table_args__ = (UniqueConstraint("task_id", "seq"), UniqueConstraint("task_id", "key"))

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id: Mapped[str] = mapped_column(ForeignKey("tasks.id"), index=True)
    seq: Mapped[int] = mapped_column(Integer)  # per task, from 1, gapless
    type: Mapped[str] = mapped_column(String(16))
    key: Mapped[str | None] = mapped_column(String(200), nullable=True)  # dedupes replays
    data: Mapped[Any] = mapped_column(_json(), nullable=True)
    at: Mapped[datetime] = mapped_column(UTCDateTime(), default=_now)


class TaskItem(Base):
    __tablename__ = "task_items"

    task_id: Mapped[str] = mapped_column(ForeignKey("tasks.id"), primary_key=True)
    index: Mapped[int] = mapped_column(Integer, primary_key=True)
    input: Mapped[Any] = mapped_column(_json(), nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="queued")
    result: Mapped[Any] = mapped_column(_json(), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    usage: Mapped[Any] = mapped_column(_json(), nullable=True)


class TaskTurn(Base):
    __tablename__ = "task_turns"
    __table_args__ = (UniqueConstraint("task_id", "step_key"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id: Mapped[str] = mapped_column(ForeignKey("tasks.id"), index=True)
    step_key: Mapped[str] = mapped_column(String(200))
    messages: Mapped[Any] = mapped_column(_json(), nullable=True)
    at: Mapped[datetime] = mapped_column(UTCDateTime(), default=_now)


class TaskNote(Base):
    """A note the model wrote, or one to-do item of its plan (`kind`)."""

    __tablename__ = "task_notes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id: Mapped[str] = mapped_column(ForeignKey("tasks.id"), index=True)
    kind: Mapped[str] = mapped_column(String(8), default="note")  # note | plan
    text: Mapped[str] = mapped_column(Text)
    status: Mapped[str | None] = mapped_column(String(16), nullable=True)  # plan items
    sources: Mapped[Any] = mapped_column(_json(), nullable=True)
    at: Mapped[datetime] = mapped_column(UTCDateTime(), default=_now)


class WebhookDelivery(Base):
    __tablename__ = "webhook_deliveries"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id: Mapped[str] = mapped_column(ForeignKey("tasks.id"), index=True)
    event: Mapped[str] = mapped_column(String(32))
    webhook_id: Mapped[str] = mapped_column(String(100))
    attempt: Mapped[int] = mapped_column(Integer, default=1)
    status_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    at: Mapped[datetime] = mapped_column(UTCDateTime(), default=_now)
    next_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)


@dataclass(frozen=True)
class TaskUsage:
    tokens_in: int
    tokens_out: int
    cost_usd: float
    tool_calls: int
    running_s: float


def _same(a: Any, b: Any) -> bool:
    return json.loads(json.dumps(a)) == json.loads(json.dumps(b))


class TaskStore:
    def __init__(self, database_url: str) -> None:
        # SQLite serialises writers: wait for the lock instead of failing
        args = {"timeout": 30} if database_url.startswith("sqlite") else {}
        self.engine: AsyncEngine = create_async_engine(database_url, connect_args=args)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)

    async def start(self) -> None:
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
            await conn.run_sync(_add_missing_columns)

    async def stop(self) -> None:
        await self.engine.dispose()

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
            id="task_" + uuid.uuid4().hex,
            shape="batch" if items is not None else "research",
            input=input,
            instruction=instruction,
            limits=limits,
            webhook_url=webhook_url,
            idempotency_key=idempotency_key or None,
            plan_snapshot=plan_snapshot,
        )
        try:
            async with self.sessions.begin() as s:
                s.add(task)
                await s.flush()
                for i, item in enumerate(items or []):
                    s.add(TaskItem(task_id=task.id, index=i, input=item))
        except IntegrityError:
            if idempotency_key and (found := await self._same_key(idempotency_key, body)):
                return found, False  # another request with the key got there first
            raise
        return task, True

    async def _same_key(self, key: str, body: dict[str, Any]) -> Task | None:
        async with self.sessions() as s:
            old = (
                await s.execute(select(Task).where(Task.idempotency_key == key))
            ).scalar_one_or_none()
            if old is None:
                return None
            stored = (
                await s.execute(
                    select(TaskItem.input)
                    .where(TaskItem.task_id == old.id)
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
            q = select(Task.id).where(Task.idempotency_key == idempotency_key)
            return (await s.execute(q)).first() is not None

    async def get(self, task_id: str) -> Task | None:
        async with self.sessions() as s:
            return (await s.execute(select(Task).where(Task.id == task_id))).scalar_one_or_none()

    async def page(
        self, status: str | Sequence[str] | None, limit: int, cursor: int | None
    ) -> tuple[list[Task], int | None]:
        """Newest first, with that status (or any of those). The cursor is the `seq` of the
        last task on the previous page."""
        query = select(Task).order_by(Task.seq.desc()).limit(limit + 1)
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
        query = select(func.count()).select_from(Task)
        if status:
            query = query.where(Task.status == status)
        async with self.sessions() as s:
            return (await s.execute(query)).scalar_one()

    async def unfinished(self) -> list[Task]:
        """Every task not in a terminal status, oldest first."""
        async with self.sessions() as s:
            q = select(Task).where(Task.status.notin_(TERMINAL)).order_by(Task.seq)
            return list((await s.execute(q)).scalars())

    async def ended_without_delivery(self, since: datetime) -> list[Task]:
        """Tasks with a webhook URL that ended at or after `since` and have no delivery
        attempt recorded."""
        async with self.sessions() as s:
            q = (
                select(Task)
                .where(
                    Task.status.in_(TERMINAL),
                    Task.webhook_url.is_not(None),
                    Task.finished_at >= since,
                    Task.id.notin_(select(WebhookDelivery.task_id)),
                )
                .order_by(Task.seq)
            )
            return list((await s.execute(q)).scalars())

    async def set_workflow(self, task_id: str, workflow_id: str, app_version: str) -> None:
        """The durable workflow now running the task, and the version it runs on."""
        async with self.sessions.begin() as s:
            await s.execute(
                update(Task)
                .where(Task.id == task_id)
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
                update(Task).where(Task.id == task_id, Task.status.notin_(TERMINAL)).values(values)
            )
            return res.rowcount > 0

    async def set_webhook_url(self, task_id: str, url: str | None) -> None:
        async with self.sessions.begin() as s:
            await s.execute(update(Task).where(Task.id == task_id).values(webhook_url=url))

    async def set_result(self, task_id: str, result: Any) -> None:
        """Set the task's result, also once it has ended (a batch's item counts, written
        after a cancel or a stop decided elsewhere)."""
        async with self.sessions.begin() as s:
            await s.execute(update(Task).where(Task.id == task_id).values(result=result))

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
            most = func.greatest if self.engine.dialect.name == "postgresql" else func.max
            until = func.coalesce(Task.counted_until, 0.0)
            start, end = window
            values["running_s"] = Task.running_s + most(0.0, end - most(start, until))
            values["counted_until"] = most(until, end)
        async with self.sessions.begin() as s:
            await s.execute(update(Task).where(Task.id == task_id).values(values))
            t = (await s.execute(select(Task).where(Task.id == task_id))).scalar_one()
        return TaskUsage(t.tokens_in, t.tokens_out, t.cost_usd, t.tool_calls, t.running_s)

    # ---- events

    async def append_event(
        self, task_id: str, type: str, data: Any, *, key: str | None = None
    ) -> int | None:
        """Add an event; returns its per-task `seq` (1, 2, 3, ...: no gaps). The number comes
        from the task's own counter, bumped in the insert's transaction, so writers queue on
        the task row. With a `key` already used on this task (a step run again after a
        crash), nothing is written and the first event's `seq` comes back.

        `status:end` is always a task's last event: once it is stored, any other event is
        refused (checked in the same transaction as the insert) and None comes back."""
        if key and (seq := await self._event_seq(task_id, key)) is not None:
            return seq
        try:
            async with self.sessions.begin() as s:
                bump = (
                    update(Task)
                    .where(Task.id == task_id)
                    .values(event_seq=Task.event_seq + 1)
                    .returning(Task.event_seq)
                )
                seq = (await s.execute(bump)).scalar_one_or_none()
                if seq is None:
                    raise LookupError("That task doesn't exist.")
                ended = select(TaskEvent.seq).where(
                    TaskEvent.task_id == task_id, TaskEvent.key == END_KEY
                )
                if (await s.execute(ended)).first() is not None:
                    raise _EndedError  # rolls the counter bump back too
                s.add(TaskEvent(task_id=task_id, seq=seq, type=type, key=key, data=data))
        except _EndedError:
            return None
        except IntegrityError:
            if key and (seq := await self._event_seq(task_id, key)) is not None:
                return seq  # the same step wrote it at the same moment
            raise
        return seq

    async def event_seq(self, task_id: str, key: str) -> int | None:
        """The `seq` of the task's event with this `key`, or None when there is none."""
        return await self._event_seq(task_id, key)

    async def _event_seq(self, task_id: str, key: str) -> int | None:
        async with self.sessions() as s:
            q = select(TaskEvent.seq).where(TaskEvent.task_id == task_id, TaskEvent.key == key)
            return (await s.execute(q)).scalar_one_or_none()

    async def waited_s(self, task_id: str, now: datetime) -> float:
        """Seconds the task spent waiting for approvals: each wait runs from its `waiting`
        event to its `waited` one (or to `now` while it is still going)."""
        async with self.sessions() as s:
            q = (
                select(TaskEvent.key, TaskEvent.at)
                .where(TaskEvent.task_id == task_id, TaskEvent.type == "waiting")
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
                .where(TaskEvent.task_id == task_id, TaskEvent.seq > seq)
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
            q = select(WebhookDelivery.id).where(
                WebhookDelivery.task_id == task_id,
                WebhookDelivery.event == event,
                WebhookDelivery.attempt == attempt,
            )
            if (await s.execute(q)).first() is None:
                s.add(
                    WebhookDelivery(
                        task_id=task_id,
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
                .where(WebhookDelivery.task_id == task_id)
                .order_by(WebhookDelivery.id)
            )
            return list((await s.execute(q)).scalars())

    # ---- batch items

    async def put_items(self, task_id: str, items: list[Any]) -> None:
        """Add the items that aren't stored yet (by position)."""
        async with self.sessions.begin() as s:
            have = set(
                (await s.execute(select(TaskItem.index).where(TaskItem.task_id == task_id)))
                .scalars()
                .all()
            )
            for i, item in enumerate(items):
                if i not in have:
                    s.add(TaskItem(task_id=task_id, index=i, input=item))

    async def item(self, task_id: str, index: int) -> TaskItem | None:
        async with self.sessions() as s:
            q = select(TaskItem).where(TaskItem.task_id == task_id, TaskItem.index == index)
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
                    TaskItem.task_id == task_id,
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
            q = select(TaskItem).where(TaskItem.task_id == task_id, TaskItem.index == index)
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
                .where(TaskItem.task_id == task_id, TaskItem.status.notin_(ITEM_DONE))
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
                TaskItem.task_id == task_id, TaskItem.status.notin_(ITEM_DONE)
            )
            return (await s.execute(q.limit(1))).first() is not None

    async def ended_batches_with_unfinished_items(self) -> list[Task]:
        """Batch tasks that have ended while some of their items haven't (the workflow that
        would have settled them was stopped first), oldest first."""
        open_items = select(TaskItem.task_id).where(TaskItem.status.notin_(ITEM_DONE))
        async with self.sessions() as s:
            q = (
                select(Task)
                .where(
                    Task.status.in_(TERMINAL),
                    Task.shape == "batch",
                    Task.id.in_(open_items),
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
                .where(TaskItem.task_id == task_id)
                .group_by(TaskItem.status)
            )
            return {status: n for status, n in (await s.execute(q)).all()}

    async def failed_items(self, task_id: str) -> list[dict[str, Any]]:
        """`{index, error}` for every failed item, in order."""
        async with self.sessions() as s:
            q = (
                select(TaskItem.index, TaskItem.error)
                .where(TaskItem.task_id == task_id, TaskItem.status == "failed")
                .order_by(TaskItem.index)
            )
            return [{"index": i, "error": e} for i, e in (await s.execute(q)).all()]

    async def item_results(self, task_id: str, max_chars: int) -> list[dict[str, Any]]:
        """`{index, status, result | error}` for the items, in order, while their JSON fits
        in `max_chars` (for the batch's summary)."""
        out: list[dict[str, Any]] = []
        size = 0
        async with self.sessions() as s:
            q = select(TaskItem).where(TaskItem.task_id == task_id).order_by(TaskItem.index)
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
            .where(TaskItem.task_id == task_id)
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
                turn = TaskTurn(task_id=task_id, step_key=step_key, messages=messages)
                s.add(turn)
                await s.flush()
                return turn.id
        except IntegrityError:
            async with self.sessions() as s:
                q = select(TaskTurn.id).where(
                    TaskTurn.task_id == task_id, TaskTurn.step_key == step_key
                )
                return (await s.execute(q)).scalar_one()

    async def update_turn(self, task_id: str, step_key: str, messages: Any) -> None:
        """Replace the record saved under `step_key` (a tool exchange that waited for an
        approval gets its final result)."""
        async with self.sessions.begin() as s:
            await s.execute(
                update(TaskTurn)
                .where(TaskTurn.task_id == task_id, TaskTurn.step_key == step_key)
                .values(messages=messages)
            )

    async def turn(self, turn_id: int) -> TaskTurn | None:
        async with self.sessions() as s:
            return (
                await s.execute(select(TaskTurn).where(TaskTurn.id == turn_id))
            ).scalar_one_or_none()

    async def find_turn(self, task_id: str, step_key: str) -> TaskTurn | None:
        """The turn saved under `step_key` (by an earlier run of that step), if any."""
        async with self.sessions() as s:
            q = select(TaskTurn).where(TaskTurn.task_id == task_id, TaskTurn.step_key == step_key)
            return (await s.execute(q)).scalar_one_or_none()

    async def turns(self, task_id: str, last_n: int) -> list[TaskTurn]:
        """The last `last_n` turns, oldest first."""
        async with self.sessions() as s:
            q = (
                select(TaskTurn)
                .where(TaskTurn.task_id == task_id)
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
            TaskTurn.task_id == task_id,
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
                TaskTurn.task_id == task_id,
                TaskTurn.step_key.like(prefix + "%"),
                msgs["kind"].as_string() == "tool",
                msgs[("tool_use", "name")].as_string().in_(("use_skill", "skill_file")),
            )
            return int((await s.execute(q)).scalar_one())

    async def set_plan(self, task_id: str, items: list[dict[str, Any]]) -> None:
        """Replace the plan: to-do items `{text, status}`."""
        async with self.sessions.begin() as s:
            await s.execute(
                delete(TaskNote).where(TaskNote.task_id == task_id, TaskNote.kind == "plan")
            )
            for item in items:
                s.add(
                    TaskNote(
                        task_id=task_id,
                        kind="plan",
                        text=str(item["text"]),
                        status=str(item.get("status", "todo")),
                    )
                )

    async def plan(self, task_id: str) -> list[dict[str, Any]]:
        async with self.sessions() as s:
            q = (
                select(TaskNote)
                .where(TaskNote.task_id == task_id, TaskNote.kind == "plan")
                .order_by(TaskNote.id)
            )
            return [{"text": n.text, "status": n.status} for n in (await s.execute(q)).scalars()]

    async def add_note(self, task_id: str, text: str, sources: list[str]) -> int:
        """Add a note (cut to 2,000 characters); the 201st raises NoteLimit."""
        async with self.sessions.begin() as s:
            q = select(func.count()).where(TaskNote.task_id == task_id, TaskNote.kind == "note")
            if (await s.execute(q)).scalar_one() >= MAX_NOTES:
                raise NoteLimit
            note = TaskNote(
                task_id=task_id, kind="note", text=text[:MAX_NOTE_CHARS], sources=list(sources)
            )
            s.add(note)
            await s.flush()
            return note.id

    async def notes(self, task_id: str) -> list[TaskNote]:
        async with self.sessions() as s:
            q = (
                select(TaskNote)
                .where(TaskNote.task_id == task_id, TaskNote.kind == "note")
                .order_by(TaskNote.id)
            )
            return list((await s.execute(q)).scalars())


def _add_missing_columns(conn: Connection) -> None:
    """Tables made by an older version of the agent get the columns added since (no
    migrations: a new column is nullable or has a default)."""
    for table in Base.metadata.sorted_tables:
        have = {c["name"] for c in inspect(conn).get_columns(table.name)}
        for column in table.columns:
            if column.name not in have:
                _add_column(conn, table, column)


def _add_column(conn: Connection, table: Table, column: Column[Any]) -> None:
    """Add one column; another replica adding it at the same moment is fine."""
    kind = column.type.compile(dialect=conn.dialect)
    if column.server_default is not None:
        kind += f" NOT NULL DEFAULT {column.server_default.arg.text}"  # type: ignore[union-attr]
    if conn.dialect.name == "postgresql":
        conn.execute(
            text(f'ALTER TABLE {table.name} ADD COLUMN IF NOT EXISTS "{column.name}" {kind}')
        )
        return
    try:
        with conn.begin_nested():
            conn.execute(text(f'ALTER TABLE {table.name} ADD COLUMN "{column.name}" {kind}'))
    except OperationalError as e:
        if "duplicate column" not in str(e).lower():
            raise
