"""Task agents' durable execution on Zerolag's one DBOS instance (`assistant.runtime`): a port
of the task template's `durable.py` without its own DBOS, queues or builds.

- Workflows and steps are declared with this module's `@workflow` and `@step` (names
  `agents.task.<function name>`). They only record the function with the runtime
  (`register_workflow`, `register_step`); `jobs.launch` wraps them afresh and registers them
  before `DBOS.launch()`, so DBOS recovers them. Import the declaring modules before launch
  (`jobs.launch` imports this one). A step called outside a workflow simply runs.
- A workflow's only argument is the task id (an item's: the task id and its index). Steps
  resolve everything else with `task_ctx(app, task_id)` from the task's row, so a redeploy
  never changes a running task and nothing secret sits in DBOS's journal.
- No DBOS queues: `admission.admit` decides in SQL when a queued task starts (`start`).
  Batch items run as child workflows with ids `{task_id}:item{i}`, at most `window` of one
  task, `agent_items_per_owner_max` of one owner's and `agent_items_max` in all at once
  (`run_children`).
- Recovery is DBOS's own for workflows of this `APP_VERSION`, plus `recover`'s startup pass.
  A change that breaks task workflows bumps `APP_VERSION`: older unfinished tasks end
  `interrupted` (no forking onto a new version, unlike the template).
- `restart_task` cancels a task's workflow and forks it from its first unfinished step:
  what an API restart does, without one (Try's "Simulate a restart", the build checks).
"""

import asyncio
import contextvars
import inspect
import logging
import re
import time
from collections import Counter
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select

from zerolag.agents.models import NativeTask, NativeTaskEvent, NativeWebhookDelivery
from zerolag.agents.scope import AgentScope
from zerolag.agents.task import messages
from zerolag.agents.task.store import END_KEY, ITEM_DONE, TERMINAL, Task, TaskItem, TaskStore
from zerolag.assistant import runtime as jobs

log = logging.getLogger(__name__)

PREFIX = "agents.task."
# The workflow each task shape runs: what `@workflow` registers for the template's
# `research_task` and `batch_task` (see `workflow_name`).
SHAPE_WORKFLOWS: dict[str, str] = {
    "research": "agents.task.research_task",
    "batch": "agents.task.batch_task",
}
WEBHOOK_WORKFLOW = "agents.task.deliver_webhook"  # (task_id, event)
# The webhook retries' waits: an ending older than their sum is never sent.
WEBHOOK_BACKOFF_S = (30, 120, 600, 3600, 6 * 3600, 24 * 3600)
EXPIRY = timedelta(hours=24)  # a task's whole life, waits for approvals excluded
WAITING = ("PENDING", "ENQUEUED")  # DBOS statuses of a workflow that hasn't finished
BROKEN = ("ERROR", "MAX_RECOVERY_ATTEMPTS_EXCEEDED")  # it ended without ending its task
DEFAULT_CONCURRENCY = 3
DEFAULT_ITEM_CONCURRENCY = 4
_ITEM_ID = re.compile(r":item\d+$")
_RESTART_ID = re.compile(r"@r(\d+)$")

# Test hook: replaces DBOS's durable sleep (`sleep`).
sleeper: Callable[[float], Awaitable[None]] | None = None

_running: dict[str, asyncio.Task[Any]] = {}  # workflow id -> its task, in this process
# batch items started and not yet seen to end -> whose item slot each holds (its payer; None
# for a build check's, outside the owners' ceiling)
_item_slots: dict[str, str | None] = {}
_restarting: set[str] = set()  # tasks whose restart is under way
_stopping: set[str] = set()  # tasks whose workflows start no new step (a restart waits)
_released: dict[str, asyncio.Event] = {}  # set when a task's hold ends
_in_flight: Counter[str] = Counter()  # steps running now, per task
_paused = False  # the API is draining: no new step starts (parked until DBOS stops)


class NotRunning(RuntimeError):
    """DBOS isn't running in this process (not launched yet, or stopping)."""

    def __init__(self) -> None:
        super().__init__("Task agents' durable execution isn't running.")


def _now() -> datetime:
    return datetime.now(UTC)


def _utc(t: datetime) -> datetime:
    return t if t.tzinfo else t.replace(tzinfo=UTC)


# --- declaring ------------------------------------------------------------------------------


def _check_async(fn: Callable[..., Any]) -> None:
    if not inspect.iscoroutinefunction(fn):
        raise TypeError(f"{fn.__qualname__} must be an async function.")


def _same_names(to: Callable[..., Any], fn: Callable[..., Any]) -> None:
    # No functools.wraps: DBOS follows __wrapped__ and would find a previous launch's state.
    to.__name__ = fn.__name__
    to.__qualname__ = fn.__qualname__
    to.__module__ = fn.__module__
    to.__doc__ = fn.__doc__


def workflow_name(fn: Callable[..., Any]) -> str:
    """The name `@workflow` (and `@step`) registers `fn` under."""
    return PREFIX + fn.__name__


def workflow[F: Callable[..., Coroutine[Any, Any, Any]]](fn: F) -> F:
    """Declare a workflow (`agents.task.<name>`). Its body must be deterministic: it only
    calls steps, `sleep` and `run_children`."""
    _check_async(fn)

    async def body(*args: Any, **kwargs: Any) -> Any:
        wid = jobs_workflow_id()
        task = asyncio.current_task()
        if wid is not None and task is not None:
            _running[wid] = task
        try:
            return await fn(*args, **kwargs)
        finally:
            if wid is not None:
                if _running.get(wid) is task:
                    del _running[wid]
                if _ITEM_ID.search(wid):
                    _item_slots.pop(wid, None)

    _same_names(body, fn)
    jobs.register_workflow(workflow_name(fn), body)
    return fn


def step[F: Callable[..., Coroutine[Any, Any, Any]]](fn: F) -> F:
    """Declare a step (`agents.task.<name>`). DBOS keeps its output, so it must be small
    (IDs, counts, a short status). Called outside a workflow, or before launch, it simply
    runs."""
    _check_async(fn)
    name = workflow_name(fn)
    jobs.register_step(name, fn)

    async def call(*args: Any, **kwargs: Any) -> Any:
        live = jobs.live(name)
        wid = jobs_workflow_id()
        if live is None or wid is None:
            return await fn(*args, **kwargs)
        if _in_step():  # a step inside a step runs inline: never parked
            return await live(*args, **kwargs)
        task_id = _base_id(wid)
        await _while_held(task_id)  # a restart is under way: start no new step
        while _paused:  # the API is draining: the step waits for the stop (it runs after)
            await asyncio.sleep(0.05)
        _in_flight[task_id] += 1
        try:
            return await live(*args, **kwargs)
        finally:
            _done_in_flight(task_id)

    _same_names(call, fn)
    return call  # type: ignore[return-value]


def pause_steps() -> None:
    """No new step starts (the API is stopping); the ones running go on."""
    global _paused
    _paused = True


def resume_steps() -> None:
    """Steps may start again (the API started; a drain ended without a stop)."""
    global _paused
    _paused = False


async def drain(timeout_s: float) -> bool:
    """The API is stopping (it has set `service.set_draining`: new tasks refused, event
    streams end): no new step starts, and the steps running now get up to `timeout_s` to
    finish. True when they all did; either way DBOS is stopped next (an unfinished step
    runs again on the next start)."""
    pause_steps()
    deadline = time.monotonic() + timeout_s
    while _in_flight and time.monotonic() < deadline:
        await asyncio.sleep(0.05)
    return not _in_flight


def jobs_workflow_id() -> str | None:
    """The id of the DBOS workflow running here, if any."""
    if not _launched():
        return None
    from dbos import DBOS

    return DBOS.workflow_id


async def _while_held(task_id: str) -> None:
    """Wait while a restart holds the task. The old workflow is cancelled here while it
    waits; the fork's workflows (started during the hold) go on once it ends."""
    while task_id in _stopping:
        await _released.setdefault(task_id, asyncio.Event()).wait()


def _hold(task_id: str) -> None:
    _stopping.add(task_id)


def _release(task_id: str) -> None:
    _stopping.discard(task_id)
    event = _released.pop(task_id, None)
    if event is not None:
        event.set()


def _done_in_flight(task_id: str) -> None:
    _in_flight[task_id] -= 1
    if _in_flight[task_id] <= 0:
        del _in_flight[task_id]


def _in_step() -> bool:
    from dbos import DBOS

    return DBOS.step_status is not None


def _launched() -> bool:
    return jobs.current_app() is not None


def app() -> Any:
    """The app whose DBOS runs the task workflows (steps reach Zerolag through it)."""
    found = jobs.current_app()
    if found is None:
        raise NotRunning
    return found


def current_attempt() -> int:
    """The attempt number (from 1) of the step that is running: above 1 only while DBOS
    retries a step that has retries turned on. Outside a step it is 1. A step re-run after
    a restart starts again at 1: DBOS records a step only when it ends."""
    if not _launched():
        return 1
    from dbos import DBOS

    status = DBOS.step_status
    if status is None or status.current_attempt is None:
        return 1
    return status.current_attempt + 1


async def sleep(seconds: float) -> None:
    """Inside a workflow: wait `seconds`, durably (a restart carries on with the rest of the
    wait, not a new one). Tests may set `sleeper` to shorten the wait."""
    from dbos import DBOS

    if sleeper is not None:
        await sleeper(seconds)
    else:
        await DBOS.sleep_async(seconds)


def _live(name: str) -> Any:
    live = jobs.live(name)
    if live is None:
        if name not in jobs._WORKFLOWS:
            raise LookupError(f"There is no workflow called {name}.")
        raise NotRunning
    return live


# --- the task's context ---------------------------------------------------------------------


@dataclass
class TaskCtx:
    """What a task's steps work with, resolved from its row (`task_ctx`). Later parts of the
    runtime fill `model` and `tools`."""

    task_id: str
    scope: AgentScope
    owner_id: str
    build_id: str | None
    store: TaskStore
    config: Any = None  # the build's AgentConfig (None: the task has no build)
    model_token: str | None = field(default=None, repr=False)
    public_url: str | None = None
    webhook_secret: str | None = field(default=None, repr=False)
    model: Any = None
    tools: Any = None


@dataclass(frozen=True)
class CheckSecrets:
    """A build check's task scope: what `task_ctx` reads for it (no row holds them). `config`:
    the checked package's, for its tasks stored without a build (a build's files are stored
    only once its checks end, and each round checks other files)."""

    model_token: str | None = field(default=None, repr=False)
    webhook_secret: str | None = field(default=None, repr=False)
    config: Any = None


def register_check(app: Any, scope: AgentScope, secrets: CheckSecrets) -> None:
    app.state.__dict__.setdefault("native_task_checks", {})[scope.name()] = secrets


def forget_check(app: Any, scope: AgentScope) -> None:
    app.state.__dict__.setdefault("native_task_checks", {}).pop(scope.name(), None)


def scope_of(task: Task) -> AgentScope:
    return AgentScope(task.project_id, task.env, task.session)  # type: ignore[arg-type]


def store_of(app: Any, task: Task) -> TaskStore:
    return TaskStore(app.state.sessionmaker, scope_of(task), task.build_id)


async def _row(app: Any, task_id: str) -> tuple[Task, str] | None:
    """The task (any scope: task ids are unique) and its project's owner."""
    from zerolag.builder.models import Project

    async with app.state.sessionmaker() as db:
        row = (
            await db.execute(
                select(NativeTask, Project.owner_id)
                .join(Project, Project.id == NativeTask.project_id)
                .where(NativeTask.id == task_id)
            )
        ).first()
    return (row[0], row[1]) if row is not None else None


async def task_ctx(app: Any, task_id: str) -> TaskCtx:
    """The context of the task with this id. Raises LookupError for no such task, and the
    router's `Unreadable` when a sealed token or secret won't open (the secret key
    changed)."""
    from zerolag.agents import config as agent_config
    from zerolag.agents import router
    from zerolag.runtime.models import AgentRuntime

    found = await _row(app, task_id)
    if found is None:
        raise LookupError(messages.TASK_NOT_FOUND)
    task, owner_id = found
    scope = scope_of(task)
    ctx = TaskCtx(task.id, scope, owner_id, task.build_id, store_of(app, task))
    if task.build_id:
        ctx.config = await agent_config.for_build(app, task.build_id)
    if scope.env == "deployed":
        async with app.state.sessionmaker() as db:
            rt = await db.scalar(
                select(AgentRuntime).where(AgentRuntime.project_id == scope.project_id)
            )
        if rt is not None:
            if rt.agent_token_sealed:
                ctx.model_token = router.open_sealed(app, rt.agent_token_sealed)
            if rt.webhook_secret_sealed:
                ctx.webhook_secret = router.open_sealed(app, rt.webhook_secret_sealed)
            if rt.slug:
                ctx.public_url = app.state.settings.agent_public_url(rt.slug)
    elif scope.env == "preview":
        session = router.preview_session(app, scope)
        if session is not None:
            ctx.model_token = session[0].model_token
    else:
        secrets = app.state.__dict__.get("native_task_checks", {}).get(scope.name())
        if secrets is not None:
            ctx.model_token = secrets.model_token
            ctx.webhook_secret = secrets.webhook_secret
            if ctx.config is None:
                ctx.config = secrets.config
    return ctx


async def delivery_ctx(app: Any, task_id: str) -> TaskCtx:
    """What a webhook delivery needs, and only that: the task's store, its agent's webhook
    secret (unsealed now) and public URL. No build config or model token is read, so a
    build that can't be loaded never stops a delivery. Raises LookupError for no such task
    and the router's `Unreadable` when the sealed secret won't open."""
    from zerolag.agents import router
    from zerolag.runtime.models import AgentRuntime

    found = await _row(app, task_id)
    if found is None:
        raise LookupError(messages.TASK_NOT_FOUND)
    task, owner_id = found
    scope = scope_of(task)
    ctx = TaskCtx(task.id, scope, owner_id, task.build_id, store_of(app, task))
    if scope.env == "deployed":
        async with app.state.sessionmaker() as db:
            rt = await db.scalar(
                select(AgentRuntime).where(AgentRuntime.project_id == scope.project_id)
            )
        if rt is not None:
            if rt.webhook_secret_sealed:
                ctx.webhook_secret = router.open_sealed(app, rt.webhook_secret_sealed)
            if rt.slug:
                ctx.public_url = app.state.settings.agent_public_url(rt.slug)
    elif scope.env != "preview":
        secrets = app.state.__dict__.get("native_task_checks", {}).get(scope.name())
        if secrets is not None:
            ctx.webhook_secret = secrets.webhook_secret
    return ctx


async def has_webhook_secret(app: Any, scope: AgentScope) -> bool:
    """Whether the agent at `scope` has a webhook secret to sign with (a task with a webhook
    URL needs one): a deployed agent's sealed on its runtime record, a check scope's as it
    registered. A Try session has none, as a preview container had none."""
    from zerolag.runtime.models import AgentRuntime

    if scope.env == "deployed":
        async with app.state.sessionmaker() as db:
            sealed = await db.scalar(
                select(AgentRuntime.webhook_secret_sealed).where(
                    AgentRuntime.project_id == scope.project_id
                )
            )
        return bool(sealed)
    if scope.env == "check":
        secrets = app.state.__dict__.get("native_task_checks", {}).get(scope.name())
        return secrets is not None and bool(secrets.webhook_secret)
    return False


def item_window(task: Task) -> int:
    """How many of a batch task's items run at once: its agent's `item_concurrency` (1-8),
    as taken when the task was made."""
    value = (task.plan_snapshot or {}).get("item_concurrency", DEFAULT_ITEM_CONCURRENCY)
    return min(max(int(value), 1), 8)


def concurrency(task: Task) -> int:
    """How many of its agent's tasks run at once (1-10), as taken when it was made."""
    value = (task.plan_snapshot or {}).get("concurrency", DEFAULT_CONCURRENCY)
    return min(max(int(value), 1), 10)


# --- starting, children, webhooks -----------------------------------------------------------


async def _top_level[T](make: Callable[[], Coroutine[Any, Any, T]]) -> T:
    """Run `make()` outside any workflow or step: DBOS refuses to start a workflow from inside
    a step (the ending paths run in steps); an empty context makes it a top-level start."""
    return await asyncio.create_task(make(), context=contextvars.Context())


async def _start_workflow(task_id: str, name: str) -> None:
    from dbos import DBOS, SetWorkflowID

    live = _live(name)

    async def go() -> None:
        with SetWorkflowID(task_id):  # starting the same task twice starts it once
            await DBOS.start_workflow_async(live, task_id)

    await _top_level(go)


async def start(app: Any, ctx: TaskCtx, task_id: str, workflow_name: str) -> str:
    """Start the named workflow for the task (admission decided it may run). Its id (the task
    id) is stored first, so the task counts as running at once; a stop before the start is
    finished by `recover`. A task started already is never started a second time; a task
    that has ended (cancelled since admission chose it) is never started: "" is returned.

    Raises NotRunning while DBOS isn't running (the task stays queued: its slot is given
    back). Any other failure to start ends the task `failed` (UNEXPECTED) and re-raises."""
    _live(workflow_name)
    task = await ctx.store.get(task_id)
    if task is None:
        raise LookupError(messages.TASK_NOT_FOUND)
    if task.workflow_id:
        return task.workflow_id
    if task.status in TERMINAL:  # ended (a cancel) after admission chose it: nothing starts
        return ""

    async def store_and_start() -> str:
        await ctx.store.set_workflow(task_id, task_id, jobs.APP_VERSION)
        try:
            await _start_workflow(task_id, workflow_name)
        except Exception as e:
            if isinstance(e, NotRunning) or not _launched() or jobs.live(workflow_name) is None:
                await _unqueue(app, task_id)
                raise NotRunning from None
            log.exception("could not start a task's workflow")
            await end_outside(app, task, "failed", messages.UNEXPECTED)
            raise
        return task_id

    # One unit a cancelled caller (a request cut off, a client gone) never splits: a stored
    # workflow id without its workflow would count as running until the next API start.
    return await shielded(store_and_start())


def _retrieve(fut: "asyncio.Future[Any]") -> None:
    if not fut.cancelled() and fut.exception() is not None:
        log.debug("a shielded task operation failed after its caller left")


async def shielded[T](coro: Coroutine[Any, Any, T]) -> T:
    """Await `coro` to the end even if the caller is cancelled: the caller sees the
    cancellation, the work goes on (its failure, once nobody waits, is only logged)."""
    fut = asyncio.ensure_future(coro)
    fut.add_done_callback(_retrieve)
    return await asyncio.shield(fut)


async def _unqueue(app: Any, task_id: str, workflow_id: str | None = None) -> bool:
    """Give a task's slot back: it waits for admission again (only while it still names
    `workflow_id`, when given). True when it was given back."""
    from sqlalchemy import update

    where = [NativeTask.id == task_id, NativeTask.status.notin_(TERMINAL)]
    if workflow_id is not None:
        where.append(NativeTask.workflow_id == workflow_id)
    async with app.state.sessionmaker.begin() as db:
        done = await db.execute(
            update(NativeTask).where(*where).values(workflow_id=None, app_version=None)
        )
    return bool(done.rowcount)


async def requeue_lost_starts(app: Any, grace_s: float) -> int:
    """Unfinished tasks that name a workflow DBOS has never heard of (a start lost between
    storing its id and starting it) count as running without running. One seen so for more
    than `grace_s` (a start under way takes milliseconds) goes back to the queue. Returns
    how many went back."""
    from dbos import DBOS

    async with app.state.sessionmaker() as db:
        rows = (
            await db.execute(
                select(NativeTask.id, NativeTask.workflow_id).where(
                    NativeTask.status.notin_(TERMINAL), NativeTask.workflow_id.is_not(None)
                )
            )
        ).all()
    seen: dict[str, float] = app.state.__dict__.setdefault("agent_lost_starts", {})
    named = {wid: task_id for task_id, wid in rows}
    known = set()
    if named:
        found = await DBOS.list_workflows_async(
            workflow_ids=list(named), load_input=False, load_output=False
        )
        known = {w.workflow_id for w in found}
    now = time.monotonic()
    lost = {wid for wid in named if wid not in known}
    for wid in list(seen):
        if wid not in lost:
            del seen[wid]
    requeued = 0
    for wid in lost:
        first = seen.setdefault(wid, now)
        if now - first < grace_s:
            continue
        del seen[wid]
        if await _unqueue(app, named[wid], wid):
            log.warning("a task's workflow never started: it waits for admission again")
            requeued += 1
    return requeued


async def run_children(workflow_name: str, task_id: str, count: int, window: int) -> None:
    """Inside a workflow: run `workflow_name(task_id, i)` for each i below `count` as child
    workflows `{task_id}:item{i}`, at most `window` of them at once (in order: item i starts
    once item i - window has ended), at most `agent_items_per_owner_max` of one owner's tasks
    (the payer, as admission counts it; a build check's are exempt) and at most
    `agent_items_max` across all tasks; then wait for them all. A child that fails or is cancelled is waited for like any other (its
    outcome is in the task store). The ids depend on the task only, so a resumed or forked
    parent re-attaches to the same children and starts none twice."""
    from dbos import DBOS, SetWorkflowID

    live = _live(workflow_name)
    window = max(1, window)
    settings = app().state.settings
    cap = max(1, settings.agent_items_max)
    per_owner = max(1, settings.agent_items_per_owner_max)
    owner = await _item_owner(app(), task_id)
    handles: list[Any] = []
    ids: list[str] = []
    waited = 0
    try:
        for i in range(count):
            if i >= window:
                await _wait_child(handles[i - window], ids[i - window])
                waited = i - window + 1
            child = f"{task_id}:item{i}"
            while child not in _item_slots and (
                len(_item_slots) >= cap or _owner_full(owner, per_owner)
            ):
                await asyncio.sleep(0.05)  # not journaled: the order of steps stays the same
            await _while_held(task_id)  # a restart is under way: start no new item
            _item_slots[child] = owner
            ids.append(child)
            _in_flight[task_id] += 1  # the restart waits for a start under way, too
            try:
                with SetWorkflowID(child):
                    handles.append(await DBOS.start_workflow_async(live, task_id, i))
            finally:
                _done_in_flight(task_id)
        for j in range(waited, count):
            await _wait_child(handles[j], ids[j])
    finally:
        for child in ids:
            _item_slots.pop(child, None)


def _owner_full(owner: str | None, per_owner: int) -> bool:
    if owner is None:
        return False
    return sum(1 for held in _item_slots.values() if held == owner) >= per_owner


async def _item_owner(app: Any, task_id: str) -> str | None:
    """Whose item slots a batch task's items take: its payer, as admission counts it (a Try
    session's: its token's account; else the project's owner). None for a build check's
    task (exempt), or when it can't be read (only the global ceiling holds then)."""
    from zerolag.builder.models import Project
    from zerolag.proxy.tokens import ModelToken

    try:
        async with app.state.sessionmaker() as db:
            row = (
                await db.execute(
                    select(NativeTask.env, NativeTask.session, Project.owner_id)
                    .join(Project, Project.id == NativeTask.project_id)
                    .where(NativeTask.id == task_id)
                )
            ).first()
            if row is None or row.env == "check":
                return None
            if row.env == "preview":
                payer = await db.scalar(
                    select(ModelToken.owner_id).where(ModelToken.id == row.session)
                )
                if payer:
                    return payer
            return row.owner_id
    except Exception:  # noqa: BLE001  (only the global ceiling holds then)
        log.warning("could not read a batch's owner: only the global item ceiling holds")
        return None


async def _wait_child(handle: Any, child: str) -> None:
    try:
        await handle.get_result()
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001, S110  (its outcome is in the task store)
        pass
    finally:
        _item_slots.pop(child, None)


async def start_webhook(app: Any, ctx: TaskCtx, task_id: str, event: str) -> None:
    """Start the webhook delivery for a task that has just ended with status `event`, when it
    has a webhook URL. Every path that ends a task calls this; the workflow's id
    (`{task_id}:webhook:{event}`) makes a second call start nothing new."""
    from dbos import DBOS, SetWorkflowID

    task = await ctx.store.get(task_id)
    if task is None or not task.webhook_url:
        return
    wid = f"{task_id}:webhook:{event}"
    if await DBOS.get_workflow_status_async(wid) is not None:
        return
    live = _live(WEBHOOK_WORKFLOW)

    async def go() -> None:
        with SetWorkflowID(wid):
            await DBOS.start_workflow_async(live, task_id, event)

    await _top_level(go)


async def cancel(app: Any, task_id: str) -> None:
    """Cancel the task's workflow and its items: no further step starts. A step already
    running isn't interrupted (DBOS steps aren't preemptible, so a tool call is never cut
    off mid-flight), but DBOS drops its result: only a fork would run it again, and an ended
    task is never forked (`restart_task` doesn't cancel until no step is in flight).
    Cancelling twice, a finished workflow, or a task never started is fine. Callers that end
    the task set its status first, so a stop in between never leaves `recover` a cancelled
    task to carry on."""
    from dbos import DBOS

    found = await _row(app, task_id)
    if found is None or not found[0].workflow_id:
        return
    wid = found[0].workflow_id
    if await DBOS.get_workflow_status_async(wid) is not None:
        await DBOS.cancel_workflow_async(wid, cancel_children=True)
    await cancel_items(app, task_id)


async def cancel_items(app: Any, task_id: str) -> int:
    """Cancel a batch task's item workflows that haven't ended, found by their ids (after a
    restart the items stay children of the first workflow, not of the fork the task names
    now). Its parent is left running: it waits for its items (a cancelled one counts as
    ended), skips the unfinished ones and writes the result. As with `cancel`, a step
    already running finishes but no further one starts, and callers set the task's final
    status first. Returns how many were cancelled."""
    from dbos import DBOS

    found = await _row(app, task_id)
    if found is None or not found[0].workflow_id:
        return 0
    items = await _unfinished_items(task_id, WAITING)
    for child in items:
        await DBOS.cancel_workflow_async(child)
    return len(items)


async def _scope_unfinished(app: Any, scope: AgentScope) -> list[Task]:
    async with app.state.sessionmaker() as db:
        q = (
            select(NativeTask)
            .where(
                NativeTask.project_id == scope.project_id,
                NativeTask.env == scope.env,
                NativeTask.session == scope.session,
                NativeTask.status.notin_(TERMINAL),
            )
            .order_by(NativeTask.seq)
        )
        return list((await db.scalars(q)).all())


async def cancel_scope(app: Any, scope: AgentScope) -> int:
    """Cancel every unfinished task of a preview or check scope whose rows are about to go
    (a Try session ending): each task's status first (`cancelled`), so a stop in between
    never leaves `recover` a running task to carry on, then its workflow and its items'
    (`cancel`: a batch's parent too, as nothing is left to sweep). No event or webhook is
    written: the scope's rows are removed next. A failure to cancel one task's workflows
    (DBOS stopping) is logged; its next step sees the status and stops. Returns how many
    tasks were ended."""
    if scope.env == "deployed":
        raise ValueError("The deployed agent's tasks are never cancelled as a scope.")
    ended = 0
    for task in await _scope_unfinished(app, scope):
        store = store_of(app, task)
        if await store.set_status(task.id, "cancelled", error=messages.CANCELLED):
            ended += 1
        try:
            await cancel(app, task.id)
        except Exception:
            log.exception("could not cancel a test session's task")
    return ended


async def end_offline(app: Any, project_id: str) -> tuple[int, bool]:
    """The deployed agent is being taken offline (undeploy): end every unfinished task of its
    deployed scope `cancelled` (TAKEN_OFFLINE), as a cancel does: its status first (a stop in
    between never leaves `recover` a running task to carry on), its final event, a
    never-started batch's items skipped, its workflow (a batch: its items; the parent writes
    the result) cancelled, then its webhook started. Run before the undeploy drops the
    agent's model token and secret, so nothing ends UNEXPECTED for want of them.
    (ended, webhooks owed): the second is True when a task of the scope has a webhook that
    may still be delivered (ended inside the retry window): the undeploy keeps the sealed
    secret for those deliveries."""
    from sqlalchemy import and_

    scope = AgentScope(project_id, "deployed")
    ended = 0
    for task in await _scope_unfinished(app, scope):
        store = store_of(app, task)
        changed = await store.set_status(task.id, "cancelled", error=messages.TAKEN_OFFLINE)
        now = await store.get(task.id)
        if now is None or now.status != "cancelled":
            continue  # it ended on its own meanwhile
        ended += int(changed)
        data = {"status": "cancelled", "error": now.error or messages.TAKEN_OFFLINE}
        await store.append_event(task.id, "status", data, key=END_KEY)
        if task.shape == "batch" and now.started_at is None:
            await store.end_batch_items(task.id)  # its workflow stops before batch_end
        try:
            if changed and task.shape != "batch":
                await cancel(app, task.id)
            elif changed:  # its parent sweeps the items and writes the result
                await cancel_items(app, task.id)
        except Exception:  # DBOS is stopping: their next step sees the status and stops
            log.exception("could not cancel an offline agent's task")
        try:
            await start_webhook(
                app, TaskCtx(task.id, scope, "", task.build_id, store), task.id, "cancelled"
            )
        except Exception:  # DBOS isn't running: `recover` starts it at the next launch
            log.exception("could not start an offline agent's task webhook")
    since = _now() - timedelta(seconds=sum(WEBHOOK_BACKOFF_S))
    async with app.state.sessionmaker() as db:
        owed = await db.scalar(
            select(NativeTask.seq)
            .where(
                NativeTask.project_id == project_id,
                NativeTask.env == "deployed",
                NativeTask.session == "",
                NativeTask.webhook_url.is_not(None),
                and_(NativeTask.finished_at.is_not(None), NativeTask.finished_at >= since),
            )
            .limit(1)
        )
    return ended, owed is not None


async def restart_scope(app: Any, scope: AgentScope) -> int:
    """`restart_task` for every running task of the scope (Try's "Simulate a restart"):
    each restarts from its checkpoint, no step running twice. Queued tasks wait for
    admission as before. Returns how many restarts are under way."""
    started = 0
    for task in await _scope_unfinished(app, scope):
        if task.workflow_id and await restart_task(app, task.id):
            started += 1
    return started


# --- restart from checkpoint ----------------------------------------------------------------


def _restart_id(task_id: str, workflow_id: str) -> str:
    """The id a restart of `workflow_id` forks to: `{task}@r1`, then `@r2`, ... Fixed, so a
    restart cut short is finished (or adopted) by `recover`, never forked twice."""
    m = _RESTART_ID.search(workflow_id)
    return f"{task_id}@r{int(m.group(1)) + 1 if m else 1}"


async def _first_unfinished_step(workflow_id: str) -> int:
    """Where a fork starts, from DBOS's own record of the steps (which numbers more than our
    steps, from 1): the first step that hasn't ended, else the one after the last."""
    from dbos import DBOS

    steps = await DBOS.list_workflow_steps_async(workflow_id)
    for s in steps:
        if s["output"] is None and s["error"] is None and not s.get("completed_at_epoch_ms"):
            return s["function_id"]
    return max((s["function_id"] for s in steps), default=0) + 1


async def _stopped(workflow_id: str) -> None:
    """Cancel a (DBOS-cancelled) workflow's task in this process, parked before its next
    step, and wait for it to end."""
    task = _running.get(workflow_id)
    if task is None or task.done():
        return
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


async def _fork(store: TaskStore, task_id: str, old: str, items: list[str]) -> None:
    """Fork the cancelled workflow `old` from its first unfinished step (adopting a fork a
    cut-short restart made), resume its cancelled items, and store the fork on the task."""
    from dbos import DBOS, SetWorkflowID

    new = _restart_id(task_id, old)
    if await DBOS.get_workflow_status_async(new) is None:
        start_step = await _first_unfinished_step(old)
        with SetWorkflowID(new):
            await DBOS.fork_workflow_async(old, start_step, application_version=jobs.APP_VERSION)
    for child in items:
        await DBOS.resume_workflow_async(child)
    await store.set_workflow(task_id, new, jobs.APP_VERSION)


async def _unfinished_items(task_id: str, statuses: tuple[str, ...]) -> list[str]:
    from dbos import DBOS

    found = await DBOS.list_workflows_async(
        workflow_id_prefix=f"{task_id}:item",
        status=list(statuses),
        load_input=False,
        load_output=False,
    )
    return [w.workflow_id for w in found]


async def restart_task(app: Any, task_id: str) -> bool:
    """Restart a running task from its checkpoint, as an API restart would, but without
    running any step twice. Returns at once (True: the restart is under way); in the
    background:
    1. the task's workflows (it and its items) start no new step, and the restart waits,
       however long it takes, for the steps already running to finish and be recorded;
    2. then DBOS cancels the workflow and its items (nothing is in flight, so nothing is
       lost: DBOS drops the result of a step that ends after a cancel) and their parked
       tasks here are cancelled;
    3. then it forks the workflow from its first unfinished step and resumes the items that
       hadn't ended.
    If the API stops during 1, DBOS resumes the task as usual; during 2-3, `recover` forks
    the cancelled workflow. False when the task has ended, never started, or its workflow
    isn't running."""
    from dbos import DBOS

    if task_id in _restarting:
        return True
    found = await _row(app, task_id)
    if found is None:
        return False
    task = found[0]
    if task.status in TERMINAL or not task.workflow_id:
        return False
    status = await DBOS.get_workflow_status_async(task.workflow_id)
    if status is None or status.status not in WAITING:
        return False
    _restarting.add(task_id)
    _hold(task_id)
    jobs.run_detached(_finish_restart(app, task, task.workflow_id))
    return True


RESTART_RETRY_S = (1.0, 4.0, 16.0)  # waits between attempts when a restart's step fails


@dataclass
class _Restart:
    """What a restart has done so far: each retry finishes only what is missing."""

    items: list[str] | None = None  # the items to resume (listed once, before the fork)
    resumed: set[str] = field(default_factory=set)


async def _finish_restart(app: Any, task: Task, old: str) -> None:
    progress = _Restart()
    try:
        while _in_flight.get(task.id):
            await asyncio.sleep(0.05)
        for attempt, wait_s in enumerate((*RESTART_RETRY_S, None)):
            try:
                await _cancel_and_fork(app, task, old, progress)
                return
            except asyncio.CancelledError:
                raise
            except Exception:
                if wait_s is None:
                    log.exception("a task's restart failed after %d attempts", attempt + 1)
                    await _restart_failed(app, task, old)
                    return
                log.warning("a task's restart failed; trying again", exc_info=True)
                await asyncio.sleep(wait_s)
    finally:
        _release(task.id)
        _restarting.discard(task.id)


def _is_item_of(task_id: str, wid: str) -> bool:
    return wid.startswith(f"{task_id}:item")


async def _cancel_and_fork(app: Any, task: Task, old: str, progress: _Restart) -> None:
    """Nothing of the task is in flight and nothing new starts (the hold): cancel `old` and
    its items in DBOS, stop them here, fork, resume the items, store the fork; unless the
    task ended meanwhile (a user's cancel): then nothing runs for it again. Run again after a
    failure, it never stops the fork or an item it already resumed: once the fork exists it
    only finishes what is missing. The hold lasts until all of it is done, so the fork's
    workflows wait (they never start a step) until then."""
    from dbos import DBOS, SetWorkflowID

    new = _restart_id(task.id, old)
    if await DBOS.get_workflow_status_async(new) is None:
        await DBOS.cancel_workflow_async(old, cancel_children=True)
        for wid in [w for w in _running if w == old or _is_item_of(task.id, w)]:
            if wid not in progress.resumed:
                await _stopped(wid)
        if await _ended(app, task.id):
            return
        items = []
        for wid in await _unfinished_items(task.id, (*WAITING, "CANCELLED")):
            status = await DBOS.get_workflow_status_async(wid)
            if status is not None and status.status in WAITING:
                await DBOS.cancel_workflow_async(wid)  # not one of old's children: cancel it
                await _stopped(wid)
            items.append(wid)
        progress.items = items
        start_step = await _first_unfinished_step(old)
        with SetWorkflowID(new):
            await DBOS.fork_workflow_async(old, start_step, application_version=jobs.APP_VERSION)
    elif progress.items is None:  # forked by an earlier restart this process didn't track
        progress.items = await _unfinished_items(task.id, ("CANCELLED",))
    for child in progress.items or []:
        if child not in progress.resumed:
            await DBOS.resume_workflow_async(child)
            progress.resumed.add(child)
    await store_of(app, task).set_workflow(task.id, new, jobs.APP_VERSION)
    if await _ended(app, task.id):
        # ended between the check and the fork (a user's cancel reached the old workflow)
        await DBOS.cancel_workflow_async(new, cancel_children=True)
        for child in progress.resumed:  # old's children: not new's, so cancelled here
            await DBOS.cancel_workflow_async(child)


async def _ended(app: Any, task_id: str) -> bool:
    found = await _row(app, task_id)
    return found is None or found[0].status in TERMINAL


async def _restart_failed(app: Any, task: Task, old: str) -> None:
    """Leave the task a note (it carries on at the next start of Zerolag: `recover` forks
    its cancelled workflow)."""
    try:
        data = {"text": messages.RESTART_FAILED, "sources": []}
        await store_of(app, task).append_event(task.id, "note", data, key=f"restart:{old}")
    except Exception:
        log.exception("could not note a task's failed restart")


# --- ending from outside --------------------------------------------------------------------


def end_data(task: Task) -> dict[str, Any]:
    """The data of an ended task's final `status` event, from its row: an ending run again
    (or finished by `recover`) writes the same."""
    return {"status": task.status} | ({"error": task.error} if task.error else {})


async def end_outside(app: Any, task: Task, status: str, error: str) -> bool:
    """End a task with `status` from outside its workflow (cancelled, never started, or ended
    in ERROR), with its final `status` event; a batch's unfinished items become `skipped`
    and its result counts them; then its webhook. False when it had already ended. Run again
    on a task it already ended so (a stop between the status and the event), it writes what
    is missing."""
    store = store_of(app, task)
    changed = await store.set_status(task.id, status, error=error)
    now = await store.get(task.id)
    if now is None or now.status != status:
        return changed
    data = {"status": status, "error": now.error or error}
    await store.append_event(task.id, "status", data, key="status:end")
    if task.shape == "batch":
        await store.end_batch_items(task.id)
    ctx = TaskCtx(task.id, scope_of(task), "", task.build_id, store)
    try:
        await start_webhook(app, ctx, task.id, status)
    except Exception:
        log.exception("could not start a task's webhook")
    return changed


async def aged_out(store: TaskStore, task: Task, now: datetime) -> bool:
    """Older than a day, with the time it spent waiting for approvals left out (like its time
    limit): it can wait for as long as the approval lasts."""
    created = _utc(task.created_at)
    if now - created < EXPIRY:
        return False
    waited = await store.waited_s(task.id, now)
    return now - (created + timedelta(seconds=waited)) >= EXPIRY


# --- recovery -------------------------------------------------------------------------------


@dataclass(frozen=True)
class RecoverReport:
    resumed: int = 0  # this version, still running: DBOS carries on with it itself
    interrupted: int = 0  # past a day, or of an older APP_VERSION: ended `interrupted`
    failed: int = 0  # its workflow raised (or kept crashing, or returned early): `failed`
    restarted: int = 0  # a restart cut short (cancelled, not forked yet): forked now
    started: int = 0  # its workflow id was stored but the workflow never started
    queued: int = 0  # never started: admission starts it
    admitted: int = 0  # started by this pass's admission
    webhooks_started: int = 0  # endings whose delivery was never started: started now
    ends_written: int = 0  # ended tasks a stop left without their final event: written now
    webhooks_cancelled: int = 0  # deliveries of an older APP_VERSION: no build resumes them


async def _unfinished(app: Any) -> list[Task]:
    async with app.state.sessionmaker() as db:
        q = select(NativeTask).where(NativeTask.status.notin_(TERMINAL)).order_by(NativeTask.seq)
        return list((await db.scalars(q)).all())


async def recover(app: Any) -> RecoverReport:
    """Run at startup, after `jobs.launch` (the template's startup rules). For every
    unfinished task, whatever its agent:
    - past a day (waits excluded): its workflow is cancelled; it ends `interrupted`;
    - never started: admission starts it (this pass admits once at the end);
    - its id stored but no workflow (a stop in between): started now;
    - its workflow ended in ERROR, crashed too often, or returned without ending the task:
      it ends `failed`;
    - of an older APP_VERSION: its workflow is cancelled; it ends `interrupted`;
    - cancelled while running (a restart cut short): forked from its first unfinished step;
    - else DBOS resumes it.
    Then ended tasks whose workflow of an older version still waits are cancelled, ended
    batches' unfinished items become `skipped`, older webhook deliveries are cancelled, ended
    tasks without their final event get it (and their webhook), and endings whose delivery
    never started (within the retry window) get one."""
    from zerolag.agents.task import admission  # it starts tasks through this module

    now = _now()
    counts = dict.fromkeys(RecoverReport.__dataclass_fields__, 0)
    for task in await _unfinished(app):
        try:
            await _recover_one(app, task, now, counts)
        except Exception:
            log.exception("could not recover a task")
    await _settle_ended(app)
    counts["webhooks_cancelled"] = await _cancel_old_webhooks()
    counts["ends_written"], counts["webhooks_started"] = await _sweep_ends(app, now)
    counts["webhooks_started"] += await _sweep_webhooks(app, now)
    counts["admitted"] = await admission.admit(app)
    return RecoverReport(**counts)


async def _recover_one(app: Any, task: Task, now: datetime, counts: dict[str, int]) -> None:
    from dbos import DBOS

    store = store_of(app, task)
    wid = task.workflow_id
    status = await DBOS.get_workflow_status_async(wid) if wid else None
    if await aged_out(store, task, now):
        if wid and status is not None and status.status in WAITING:
            await DBOS.cancel_workflow_async(wid, cancel_children=True)
        if await end_outside(app, task, "interrupted", messages.EXPIRED):
            counts["interrupted"] += 1
        return
    if not wid:
        counts["queued"] += 1
        return
    if status is None:
        await _start_workflow(wid, SHAPE_WORKFLOWS[task.shape])
        counts["started"] += 1
        return
    if status.status in BROKEN or status.status == "SUCCESS":
        if await end_outside(app, task, "failed", messages.UNEXPECTED):
            counts["failed"] += 1
        return
    if (status.app_version or "") != jobs.APP_VERSION:
        if status.status in WAITING:
            await DBOS.cancel_workflow_async(wid, cancel_children=True)
        if await end_outside(app, task, "interrupted", messages.INTERRUPTED_UPDATE):
            counts["interrupted"] += 1
        return
    if status.status == "CANCELLED":
        items = await _unfinished_items(task.id, ("CANCELLED",))
        await _fork(store, task.id, wid, items)
        counts["restarted"] += 1
        return
    counts["resumed"] += int(status.status in WAITING)


def _task_workflow_names() -> list[str]:
    return [n for n in jobs._WORKFLOWS if n.startswith(PREFIX) and n != WEBHOOK_WORKFLOW]


def _base_id(workflow_id: str) -> str:
    return workflow_id.partition("@")[0].partition(":")[0]


async def _settle_ended(app: Any) -> None:
    """Ended tasks whose workflow of an older version still waits: cancel it (with its
    items), since no build resumes it. Then ended batches with unfinished items whose
    workflow won't settle them (it isn't waiting on this version): their items become
    `skipped` and the result counts them."""
    from dbos import DBOS

    names = _task_workflow_names()
    if names:
        for old in await DBOS.list_workflows_async(
            name=names, status=list(WAITING), load_input=False, load_output=False
        ):
            if (old.app_version or "") == jobs.APP_VERSION:
                continue
            found = await _row(app, _base_id(old.workflow_id))
            if found is None or found[0].status in TERMINAL:
                await DBOS.cancel_workflow_async(old.workflow_id, cancel_children=True)
    open_items = select(TaskItem.task_pk).where(TaskItem.status.notin_(ITEM_DONE))
    async with app.state.sessionmaker() as db:
        q = select(NativeTask).where(
            NativeTask.status.in_(TERMINAL),
            NativeTask.shape == "batch",
            NativeTask.seq.in_(open_items),
        )
        ended = list((await db.scalars(q)).all())
    for task in ended:
        status = (
            await DBOS.get_workflow_status_async(task.workflow_id) if task.workflow_id else None
        )
        if (
            status is not None
            and status.status in WAITING
            and (status.app_version or "") == jobs.APP_VERSION
        ):
            continue  # DBOS resumes it here, and its own ending settles the items
        await store_of(app, task).end_batch_items(task.id)


async def _cancel_old_webhooks() -> int:
    """Webhook deliveries of an older APP_VERSION still waiting: their steps may not replay
    on this one, so they are cancelled (no forking)."""
    from dbos import DBOS

    if WEBHOOK_WORKFLOW not in jobs._WORKFLOWS:
        return 0
    cancelled = 0
    for old in await DBOS.list_workflows_async(
        name=WEBHOOK_WORKFLOW, status=list(WAITING), load_input=False, load_output=False
    ):
        if (old.app_version or "") != jobs.APP_VERSION:
            await DBOS.cancel_workflow_async(old.workflow_id)
            cancelled += 1
    return cancelled


def _not_moving() -> Any:
    """Leaves out the tasks copied from a task container whose move isn't finished yet (its
    agent's `legacy_copied_at` still empty): the move ends them and starts their webhooks
    itself once its last copy is in (`legacy.end_interrupted`, `resume_webhooks`), and that
    copy may still change them. The API's startup runs this recovery before the deploys'
    (which resume such moves), so without this a sweep could end one too early."""
    from sqlalchemy import exists, or_

    from zerolag.agents.legacy import CONTAINER_VERSION
    from zerolag.runtime.models import AgentRuntime

    moving = exists().where(
        AgentRuntime.project_id == NativeTask.project_id, AgentRuntime.legacy_copied_at.is_(None)
    )
    return or_(NativeTask.runtime_version != CONTAINER_VERSION, ~moving)


async def _sweep_ends(app: Any, now: datetime) -> tuple[int, int]:
    """Ended tasks without their final `status` event: a stop came between the status and
    the event. Write it from the row and start the webhook when the ending is inside the
    retry window, whatever the task's workflow is doing: one still waiting (a durable wait
    can last a day) would write the same event, deduplicated by its key, and start the same
    webhook, deduplicated by its workflow id. (written, webhooks started)."""
    from dbos import DBOS
    from sqlalchemy import and_, exists

    since = now - timedelta(seconds=sum(WEBHOOK_BACKOFF_S))
    has_end = exists().where(
        and_(NativeTaskEvent.task_pk == NativeTask.seq, NativeTaskEvent.key == END_KEY)
    )
    async with app.state.sessionmaker() as db:
        q = (
            select(NativeTask)
            .where(NativeTask.status.in_(TERMINAL), ~has_end, _not_moving())
            .order_by(NativeTask.seq)
        )
        found = list((await db.scalars(q)).all())
    written = started = 0
    for task in found:
        try:
            store = store_of(app, task)
            await store.append_event(task.id, "status", end_data(task), key=END_KEY)
            written += 1
            finished = _utc(task.finished_at) if task.finished_at else None
            if not task.webhook_url or finished is None or finished < since:
                continue
            wid = f"{task.id}:webhook:{task.status}"
            if await DBOS.get_workflow_status_async(wid) is not None:
                continue
            if await store.deliveries(task.id):  # sent already (rows brought from elsewhere)
                continue
            await start_webhook(
                app,
                TaskCtx(task.id, scope_of(task), "", task.build_id, store),
                task.id,
                task.status,
            )
            started += 1
        except Exception:
            log.exception("could not finish a task's ending")
    return written, started


async def _sweep_webhooks(app: Any, now: datetime) -> int:
    """Tasks that ended inside the retry window with a webhook URL and no delivery attempt:
    the API stopped between the ending and starting the delivery. Start it (a no-op when one
    exists). Older endings are never sent."""
    from dbos import DBOS

    since = now - timedelta(seconds=sum(WEBHOOK_BACKOFF_S))
    async with app.state.sessionmaker() as db:
        q = (
            select(NativeTask)
            .where(
                NativeTask.status.in_(TERMINAL),
                NativeTask.webhook_url.is_not(None),
                NativeTask.finished_at >= since,
                NativeTask.seq.notin_(select(NativeWebhookDelivery.task_pk)),
                _not_moving(),
            )
            .order_by(NativeTask.seq)
        )
        ended = list((await db.scalars(q)).all())
    started = 0
    for task in ended:
        if await DBOS.get_workflow_status_async(f"{task.id}:webhook:{task.status}") is not None:
            continue
        ctx = TaskCtx(task.id, scope_of(task), "", task.build_id, store_of(app, task))
        try:
            await start_webhook(app, ctx, task.id, task.status)
            started += 1
        except Exception:
            log.exception("could not start a task's webhook")
    return started
