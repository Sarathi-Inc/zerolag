"""Durable execution: a thin facade over DBOS, the only module (with workflows.py) that
imports it.

Workflows and steps are declared with this module's `@workflow` and `@step`, never with
DBOS's decorators. Those only record the function. `Durable.launch()` then hands them all to
DBOS in one go: it clears DBOS's process-wide registry, registers every recorded function,
constructs DBOS and launches it. This is the order DBOS 3.7.0 needs (a workflow registered
after `DBOS.launch()` is missed by the recovery that launch runs), and doing it at launch
rather than at import means two rendered packages imported in one process (as the tests
do) never trip DBOS's "registered by two different functions" check. So: import the
modules that declare workflows before `launch()` (main.py imports workflows.py at the top).

DBOS is one per process: `launch()` raises RuntimeError while another instance is live, and
`shutdown()` destroys it. Launch DBOS from the app's event loop: workflows then run on that
loop, next to the task store's connections.

Batch items run as child workflows on one queue, `items`, partitioned by task ID with
`partition_concurrency = item_concurrency`: each task runs at most that many items at once,
whatever other tasks do. (DBOS 3.7.0 can register a queue per task after launch, but each
queue gets a polling thread that lives until the queue is deleted; one partitioned queue
gives the same per-task limit with one thread.)
"""

import asyncio
import contextvars
import inspect
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import dbos._dbos as _dbos_internal  # its live-instance slot: DBOS() would hand it back
from dbos import DBOS, SetEnqueueOptions, SetWorkflowID

from . import messages
from .limits import aged_out
from .settings import Settings
from .taskstore import TERMINAL, TaskStore
from .webhooks import BACKOFF_S

QUEUE = "tasks"
ITEMS_QUEUE = "items"
WAITING = ("PENDING", "ENQUEUED")  # DBOS statuses of a workflow that hasn't finished
BROKEN = ("ERROR", "MAX_RECOVERY_ATTEMPTS_EXCEEDED")  # it ended without ending its task

_workflows: dict[str, Callable[..., Coroutine[Any, Any, Any]]] = {}  # declared
_steps: dict[str, Callable[..., Coroutine[Any, Any, Any]]] = {}
_live: dict[str, Callable[..., Coroutine[Any, Any, Any]]] = {}  # registered with DBOS
_current: "Durable | None" = None


class Draining(Exception):
    """The agent is stopping: it starts no new tasks."""

    def __init__(self) -> None:
        super().__init__(messages.DRAINING)


@dataclass(frozen=True)
class RecoverReport:
    resumed: int  # same version: DBOS carries on with them itself
    forked: int  # an older build of this template major: moved onto this build
    interrupted: int  # ended: another template major or shape, or past 24 hours
    webhooks_forked: int = 0  # webhook deliveries of an older build, moved onto this one
    webhooks_started: int = 0  # endings whose delivery was never started: started now
    failed: int = 0  # its workflow raised (ERROR) or kept crashing: ended `failed`


def workflow[F: Callable[..., Coroutine[Any, Any, Any]]](fn: F) -> F:
    """Declare a workflow. Its body must be deterministic: it only calls steps."""
    _check_async(fn)
    _declare(_workflows, fn)
    return fn


def step[F: Callable[..., Coroutine[Any, Any, Any]]](fn: F) -> F:
    """Declare a step. Its output is kept by DBOS, so it must be small (at most 2 KB of
    JSON: IDs, counts, a short status). Called outside a workflow, or before
    launch, it simply runs."""
    _check_async(fn)
    name = fn.__qualname__
    _declare(_steps, fn)

    async def call(*args: Any, **kwargs: Any) -> Any:
        live = _live.get(name)
        if live is None or _current is None:
            return await fn(*args, **kwargs)
        return await _current._run_step(live, args, kwargs)

    _copy_names(call, fn)
    call.__doc__ = fn.__doc__
    return call  # type: ignore[return-value]


def current() -> "Durable":
    """The launched facade (steps use it to reach the task store)."""
    if _current is None:
        raise RuntimeError("Durable execution isn't running.")
    return _current


def step_attempt() -> int:
    """The attempt number (from 1) of the step that is running: above 1 only while DBOS
    retries a step that has retries turned on. Outside a step it is 1. A step re-run after
    a crash starts again at 1: DBOS records a step only when it ends."""
    status = DBOS.step_status
    if status is None or status.current_attempt is None:
        return 1
    return status.current_attempt + 1


async def sleep(seconds: float) -> None:
    """Inside a workflow: wait `seconds`, durably (a restart carries on with the rest of
    the wait, not a new one). Tests may set `Durable.sleeper` to skip the wait."""
    d = current()
    if d.sleeper is not None:
        await d.sleeper(seconds)
    else:
        await DBOS.sleep_async(seconds)


async def run_children(workflow: str, task_id: str, count: int) -> None:
    """Inside a workflow: queue `workflow(task_id, i)` for each i below `count` on the items
    queue (at most `item_concurrency` of one task run at once), then wait for them all. A
    child that fails or is cancelled is waited for like any other: children keep their own
    state in the task store. Child IDs derive from the calling workflow's ID, so a re-run
    starts none twice and a fork (a new ID) starts its own."""
    d = current()
    parent = DBOS.workflow_id
    handles = []
    for i in range(count):
        with (
            SetWorkflowID(f"{parent}:item{i}"),
            SetEnqueueOptions(queue_partition_key=task_id),
        ):
            handles.append(await d._items.enqueue_async(_live[workflow], task_id, i))
    for handle in handles:
        try:
            await handle.get_result()
        except Exception:  # noqa: BLE001, S110  (its outcome is in the task store)
            pass


def _declare(table: dict[str, Callable[..., Any]], fn: Callable[..., Any]) -> None:
    """Record `fn` under its name. The same function declared again (its module imported
    again) replaces itself; another function with that name is refused, since DBOS's journal
    knows workflows and steps by name only."""
    old = table.get(fn.__qualname__)
    if old is not None and old.__module__ != fn.__module__:
        raise ValueError(f"{fn.__qualname__} is already declared in {old.__module__}.")
    table[fn.__qualname__] = fn


def _check_async(fn: Callable[..., Any]) -> None:
    if not inspect.iscoroutinefunction(fn):
        raise TypeError(f"{fn.__qualname__} must be an async function.")


def _copy_names(to: Callable[..., Any], fn: Callable[..., Any]) -> None:
    # No functools.wraps: DBOS follows __wrapped__ and would find a previous launch's state.
    to.__name__ = fn.__name__
    to.__qualname__ = fn.__qualname__
    to.__module__ = fn.__module__


def _now() -> datetime:
    return datetime.now(UTC)


class Durable:
    def __init__(
        self,
        settings: Settings,
        store: TaskStore,
        now: Callable[[], datetime] = _now,
        *,
        model: Any = None,
        tools: Any = None,
    ) -> None:
        """`model` (a `Model` built with `max_retries=0`) and `tools` (a `ToolAdapter`) are
        what the workflows' steps call, through `current()`."""
        self.settings = settings
        self.store = store
        self.now = now
        self.model = model
        self.tools = tools
        self.draining = False
        self.webhook_resolver: Any = None  # DNS for webhook destinations (None: the OS's)
        self.webhook_client: Callable[[], Any] | None = None  # tests: the HTTP client
        self.sleeper: Callable[[float], Awaitable[None]] | None = None  # tests: skip waits
        self._launched = False
        self._queue: Any = None
        self._items: Any = None
        self._running_steps = 0
        self._tasks: set[asyncio.Task[Any]] = set()  # this process's running workflows

    # ---- lifecycle

    async def launch(self) -> None:
        """Register the declared workflows and steps, then start DBOS. DBOS itself resumes
        the unfinished workflows of this `application_version`."""
        global _current
        if _dbos_internal._dbos_global_instance is not None:
            raise RuntimeError("DBOS is already running in this process.")
        DBOS.destroy(destroy_registry=True)  # no instance: only clears the registry
        _live.clear()
        for name, fn in _steps.items():
            _live[name] = DBOS.step(name=name)(self._step_body(fn))
        for name, fn in _workflows.items():
            _live[name] = DBOS.workflow(name=name)(self._workflow_body(fn))
        DBOS(
            config={
                "name": "agent",
                "system_database_url": self.settings.dbos_url,
                "application_version": self.settings.app_version,
            }
        )
        try:
            DBOS.launch()
            self._queue = await DBOS.register_queue_async(
                QUEUE,
                worker_concurrency=self.settings.task.concurrency,
                polling_interval_sec=0.5,
                on_conflict="always_update",
            )
            self._items = await DBOS.register_queue_async(
                ITEMS_QUEUE,
                partition_concurrency=self.settings.task.item_concurrency,
                polling_interval_sec=0.2,
                on_conflict="always_update",
            )
        except BaseException:
            DBOS.destroy()
            raise
        self._launched = True
        _current = self

    async def shutdown(self, grace_s: float) -> None:
        """Start no new tasks or steps; give running steps up to `grace_s` seconds to end;
        then stop. Unfinished workflows stay pending in DBOS and resume on the next start."""
        global _current
        self.draining = True
        if not self._launched:
            return
        loop = asyncio.get_running_loop()
        deadline = loop.time() + grace_s
        while self._running_steps and loop.time() < deadline:
            await asyncio.sleep(0.05)
        for task in list(self._tasks):
            task.cancel()  # DBOS doesn't record a cancelled asyncio task: it stays pending
        await asyncio.gather(*self._tasks, return_exceptions=True)
        # off the loop: DBOS's threads may still hand coroutines to it while it stops
        await asyncio.to_thread(DBOS.destroy)
        for task in list(self._tasks):  # dequeued while stopping; parked before any step
            task.cancel()
        self._launched = False
        if _current is self:
            _current = None

    async def _run_step(self, live: Callable[..., Any], args: Any, kwargs: Any) -> Any:
        """Run a DBOS step, counted until DBOS has recorded its output. While stopping, a
        step doesn't start at all: it waits to be cancelled and runs after the restart."""
        if self.draining:
            await asyncio.get_running_loop().create_future()
        self._running_steps += 1
        try:
            return await live(*args, **kwargs)
        finally:
            self._running_steps -= 1

    @staticmethod
    def _step_body(fn: Callable[..., Coroutine[Any, Any, Any]]) -> Any:
        async def body(*args: Any, **kwargs: Any) -> Any:
            return await fn(*args, **kwargs)

        _copy_names(body, fn)  # a new function per launch: DBOS keeps state on it
        return body

    def _workflow_body(self, fn: Callable[..., Coroutine[Any, Any, Any]]) -> Any:
        async def body(*args: Any, **kwargs: Any) -> Any:
            task = asyncio.current_task()
            if task is not None:
                self._tasks.add(task)
            try:
                return await fn(*args, **kwargs)
            finally:
                if task is not None:
                    self._tasks.discard(task)

        _copy_names(body, fn)
        return body

    # ---- tasks

    async def start(self, task_id: str, workflow: str) -> str:
        """Queue the named workflow for the task (`task_id` is its only argument). At most
        `task.concurrency` run at once in this process. Returns the workflow ID, also
        stored on the task."""
        if self.draining:
            raise Draining
        if workflow not in _workflows:
            raise LookupError(f"There is no workflow called {workflow}.")
        task = await self.store.get(task_id)
        if task is not None and task.workflow_id:  # started already: never a second run
            return task.workflow_id
        with SetWorkflowID(task_id):  # starting the same task twice starts it once
            handle = await self._queue.enqueue_async(_live[workflow], task_id)
        workflow_id = handle.get_workflow_id()
        await self.store.set_workflow(task_id, workflow_id, self.settings.app_version)
        return workflow_id

    async def start_webhook(self, task_id: str, event: str) -> None:
        """Start the `deliver_webhook` workflow for a task that has just ended with status
        `event`, when the task has a webhook URL. Every path that ends a task calls this;
        the workflow's ID makes a second call (a repeated ending, a step run again) start
        nothing new."""
        task = await self.store.get(task_id)
        if task is None or not task.webhook_url:
            return
        if await DBOS.get_workflow_status_async(f"{task_id}:webhook:{event}") is not None:
            return  # started already (maybe since forked onto a newer build)

        async def start() -> None:
            with SetWorkflowID(f"{task_id}:webhook:{event}"):
                await DBOS.start_workflow_async(_live["deliver_webhook"], task_id, event)

        # DBOS refuses to start a workflow from inside a step (the ending paths run in
        # steps); an empty context makes this a top-level start, which it allows.
        await asyncio.create_task(start(), context=contextvars.Context())

    async def cancel(self, task_id: str) -> None:
        """Cancel the task's workflow. DBOS 3.7.0 interrupts the step that is running (it
        cancels that step's asyncio task), so the step's work may be cut off mid-way, and no
        further step starts. Cancelling twice, a finished workflow, or a task never started
        is fine."""
        task = await self.store.get(task_id)
        if task is None or not task.workflow_id:
            return
        if await DBOS.get_workflow_status_async(task.workflow_id) is None:
            return
        await DBOS.cancel_workflow_async(task.workflow_id)

    async def recover(self) -> RecoverReport:
        """Run at startup, before serving (spec §6.3). For every unfinished task:
        - past 24 hours: cancel its workflow; the task ends `interrupted` (EXPIRED);
        - its workflow ended in ERROR (or crashed too often) without ending the task: the
          task ends `failed` (UNEXPECTED);
        - its workflow is from this version: DBOS resumes it itself;
        - from an older build of the same template major, with the same shape: fork it onto
          this version from its first unfinished step, then cancel the old one (a recover
          cut short finishes on the next start: an existing fork is adopted, and a
          cancelled old workflow with no fork is forked);
        - anything else still waiting: cancel it; the task ends `interrupted`
          (INTERRUPTED_UPDATE).
        Then tasks that ended while an older build's workflow still waited (a cancel, or the
        daily cap, just before a redeploy): that workflow is cancelled (no build resumes
        it) and a batch's unfinished items become `skipped`, with its result."""
        resumed = forked = interrupted = failed = 0
        current_version = self.settings.app_version
        major = current_version.partition("+")[0].partition(".")[0] + "."  # "task@1."
        for task in await self.store.unfinished():
            status = (
                await DBOS.get_workflow_status_async(task.workflow_id) if task.workflow_id else None
            )
            if await aged_out(self.store, task, self.now()):
                if status is not None and status.status in WAITING:
                    await DBOS.cancel_workflow_async(task.workflow_id, cancel_children=True)
                if await self.interrupt(task, messages.EXPIRED):
                    interrupted += 1
                continue
            if status is None:
                continue
            if status.status in BROKEN:
                if await self.end_outside(task, "failed", messages.UNEXPECTED):
                    failed += 1
                continue
            version = status.app_version or ""
            if version == current_version:
                resumed += int(status.status in WAITING)
                continue
            fork_id = f"{task.id}@{current_version}"
            if await DBOS.get_workflow_status_async(fork_id) is not None:
                # forked by a recover that stopped before it cancelled the old workflow
                # or stored the fork: finish that recover's work
                if status.status in WAITING:
                    await DBOS.cancel_workflow_async(task.workflow_id, cancel_children=True)
                await self.store.set_workflow(task.id, fork_id, current_version)
                forked += 1
                continue
            # CANCELLED with no fork: a recover stopped between cancelling and forking
            # (older builds cancelled first), so it still needs one
            if status.status not in (*WAITING, "CANCELLED"):
                continue
            shape = (task.plan_snapshot or {}).get("shape")
            if version.startswith(major) and shape == self.settings.task.shape:
                # a batch starts over: its children belong to the old workflow, and items
                # already done return at once from the task store
                start_step = (
                    1 if shape == "batch" else await self._first_unfinished_step(task.workflow_id)
                )
                # fork first, then cancel the old one, then store the fork: a stop
                # between any two leaves the fork for the next recover to adopt
                with SetWorkflowID(fork_id):
                    handle = await DBOS.fork_workflow_async(
                        task.workflow_id,
                        start_step,
                        application_version=current_version,
                        queue_name=QUEUE,
                    )
                if status.status in WAITING:
                    await DBOS.cancel_workflow_async(task.workflow_id, cancel_children=True)
                await self.store.set_workflow(task.id, handle.get_workflow_id(), current_version)
                forked += 1
            else:
                if status.status in WAITING:
                    await DBOS.cancel_workflow_async(task.workflow_id, cancel_children=True)
                if await self.interrupt(task, messages.INTERRUPTED_UPDATE):
                    interrupted += 1
        await self._settle_ended()
        wh_forked = await self._recover_webhooks()
        wh_started = await self._sweep_webhooks()
        return RecoverReport(resumed, forked, interrupted, wh_forked, wh_started, failed)

    async def _settle_ended(self) -> None:
        """Ended tasks whose workflow of an older build still waits: cancel it (with its
        items), since no build resumes it. Then ended batches with unfinished items whose
        workflow won't settle them (it isn't waiting on this build): their items become
        `skipped` and the result counts them."""
        current_version = self.settings.app_version
        for old in await DBOS.list_workflows_async(
            queue_name=QUEUE, status=list(WAITING), load_input=False, load_output=False
        ):
            if (old.app_version or "") == current_version:
                continue
            task = await self.store.get(old.workflow_id.partition("@")[0])
            if task is None or task.status in TERMINAL:
                await DBOS.cancel_workflow_async(old.workflow_id, cancel_children=True)
        for task in await self.store.ended_batches_with_unfinished_items():
            status = (
                await DBOS.get_workflow_status_async(task.workflow_id) if task.workflow_id else None
            )
            if (
                status is not None
                and status.status in WAITING
                and (status.app_version or "") == current_version
            ):
                continue  # DBOS resumes it here, and its batch_end settles the items
            await self.store.end_batch_items(task.id)

    async def _recover_webhooks(self) -> int:
        """Webhook deliveries (which wait up to 31 hours between attempts) of an older build
        of this template major: fork each onto this build from its first unfinished step,
        then cancel the old one (an existing fork is adopted, as for tasks). Attempts are
        recorded once each and `webhook-id` doesn't depend on the workflow's ID, so the
        replay sends nothing twice that a receiver wouldn't drop. Another major's are
        cancelled: their steps may not replay."""
        current_version = self.settings.app_version
        major = current_version.partition("+")[0].partition(".")[0] + "."
        forked = 0
        for old in await DBOS.list_workflows_async(
            name="deliver_webhook", status=list(WAITING), load_input=False, load_output=False
        ):
            if (old.app_version or "") == current_version:
                continue
            base = old.workflow_id.partition("@")[0]
            fork_id = f"{base}@{current_version}"
            if await DBOS.get_workflow_status_async(fork_id) is None:
                if not (old.app_version or "").startswith(major):
                    await DBOS.cancel_workflow_async(old.workflow_id)
                    continue
                start_step = await self._first_unfinished_step(old.workflow_id)
                with SetWorkflowID(fork_id):
                    await DBOS.fork_workflow_async(
                        old.workflow_id,
                        start_step,
                        application_version=current_version,
                    )
            await DBOS.cancel_workflow_async(old.workflow_id)
            forked += 1
        return forked

    async def _sweep_webhooks(self) -> int:
        """Tasks that ended inside the retry window with a webhook URL and no delivery
        attempt: the agent stopped between the ending and starting the delivery. Start it
        (a no-op when one exists). Older endings are never sent."""
        since = self.now() - timedelta(seconds=sum(BACKOFF_S))
        started = 0
        for task in await self.store.ended_without_delivery(since):
            if await DBOS.get_workflow_status_async(f"{task.id}:webhook:{task.status}") is None:
                await self.start_webhook(task.id, task.status)
                started += 1
        return started

    async def interrupt(self, task: Any, error: str) -> bool:
        """End a task `interrupted` from outside its workflow (whose workflow was
        cancelled, or never started): see `end_outside`."""
        return await self.end_outside(task, "interrupted", error)

    async def end_outside(self, task: Any, status: str, error: str) -> bool:
        """End a task with `status` from outside its workflow (cancelled, never started, or
        ended in ERROR), with its final `status` event; a batch's unfinished items become
        `skipped` and its result counts the items. False when it had already ended. Run
        again on a task it already ended so (a stop between the status and the event), it
        writes what is missing."""
        changed = await self.store.set_status(task.id, status, error=error)
        now = await self.store.get(task.id)
        if now is None or now.status != status:
            return changed
        data = {"status": status, "error": now.error or error}
        await self.store.append_event(task.id, "status", data, key="status:end")
        if task.shape == "batch":
            await self.store.end_batch_items(task.id)
        await self.start_webhook(task.id, status)
        return changed

    async def _first_unfinished_step(self, workflow_id: str) -> int:
        """Where a fork starts, from DBOS's own record of the steps (which numbers more
        than our steps, and from 1): the first step that hasn't ended, else the one after
        the last. DBOS records a step when it ends, so usually that's the one after."""
        steps = await DBOS.list_workflow_steps_async(workflow_id)
        for s in steps:
            if s["output"] is None and s["error"] is None and not s.get("completed_at_epoch_ms"):
                return s["function_id"]
        return max((s["function_id"] for s in steps), default=0) + 1
