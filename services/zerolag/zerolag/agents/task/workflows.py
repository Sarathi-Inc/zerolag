"""The research workflow inside Zerolag: a port of the task template's `workflows.py`,
declared with `durable.workflow` and `durable.step` (names `agents.task.<function name>`).

`assistant.runtime.launch` imports this module, so every workflow is declared before DBOS
launches. A workflow's name is kept in DBOS's journal: never rename one, and keep the order
and kind of its steps replayable by older journals (a change that breaks them bumps
`APP_VERSION`).

`research_task`: each loop iteration is one model turn (a step), then one step per tool
call it asked for (internal tools too). Every step first checks the task: a cancel, a
reached limit or its 24 hours passing ends the loop before any model or tool call. An
unexpected error ends the task `failed` (`task_error`). Step outputs are small (IDs,
counts, a short sentence); turns, tool results and notes live in the task store, and every
event a step writes carries a key derived from the step's key, so a step run again after a
crash writes no event twice.

Every step takes the task id first and runs with the task's context (`task_context`:
`durable.task_ctx` resolved from the task's row, plus the agent's model and tools), which
`current()` returns inside it. Nothing secret goes into DBOS's journal. Models go only
through Zerolag's gateway with the agent's token (`agents.model.Model`, `max_retries=0`:
`retry.with_model_retries` is the only retry layer), tools through the tool gateway
(`agents.tools.ToolAdapter`).

The step bodies `run_turn` and `run_tool` are shared with the batch shape: a `Scope` says
whose turns they run (the research task, or one batch item) and how that one's context,
tools, limits and ending differ.

Re-runs after a crash: a saved turn under the step's key is reused (no second model call);
a saved tool exchange under the step's key means the call happened (it is not made again);
for a tool that isn't safe to repeat (`zerolag.tools.registry`, `repeatable=False`), a
`marker` event `started:{key}` written before the call, found without the exchange, means
the outcome is unknown (UNKNOWN_OUTCOME). `marker` events are internal: the event stream
leaves them out.
"""

import json
import logging
import time
from collections.abc import Awaitable, Callable, Coroutine
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
from typing import Any

from zerolag.agents import skills as skills_local
from zerolag.agents.model import Model, ModelError, Usage, text_of
from zerolag.agents.task import durable, internal_tools, messages, webhooks
from zerolag.agents.task.context import FULL_EXCHANGES, build_context
from zerolag.agents.task.durable import TaskCtx, sleep, step, workflow
from zerolag.agents.task.limits import Limits, aged_out, stop_reason
from zerolag.agents.task.retry import cost_of, with_model_retries
from zerolag.agents.task.settings import TaskSpec, spec_of
from zerolag.agents.task.store import END_KEY, TERMINAL, Task, TaskNote, TaskUsage
from zerolag.agents.tools import (
    MAX_RESULT_CHARS,
    SYSTEM_SUFFIX,
    TRUNCATED,
    Outcome,
    ToolAdapter,
    approval_id,
    browser_run_id,
    neutralise,
    source_urls,
)
from zerolag.tools import registry

log = logging.getLogger(__name__)

# Test hook: the time steps see ("now"): a task's age is measured against it.
clock: Callable[[], datetime] = lambda: datetime.now(UTC)
# Test hooks: webhook destinations' DNS (None: the OS's) and the HTTP client deliveries use.
webhook_resolver: webhooks.Resolver | None = None
webhook_client: Callable[[], Any] | None = None

_CTX: ContextVar[TaskCtx | None] = ContextVar("agents_task_ctx", default=None)


# ---- the task's context inside a step


def current() -> TaskCtx:
    """The context of the task whose step is running (see `task_step`)."""
    ctx = _CTX.get()
    if ctx is None:
        raise RuntimeError("This runs only inside a task's step.")
    return ctx


def _base(client: Any) -> str | None:
    url = str(client.base_url).rstrip("/")
    return url or None


async def task_context(app: Any, task_id: str) -> TaskCtx:
    """`durable.task_ctx` with the agent's model and tools: both reach Zerolag's own
    gateways in-process (`app.state.native_model_http`, `native_tools_http`) with the
    agent's model token, which meters and limits them. Without a build (no config) or a
    token there is no model, and the task's first model call fails it."""
    ctx = await durable.task_ctx(app, task_id)
    config = ctx.config
    if config is None:
        ctx.tools = ToolAdapter([])
        return ctx
    if ctx.model is None and ctx.model_token:
        http = app.state.native_model_http
        ctx.model = Model(config.model, ctx.model_token, _base(http), http, max_retries=0)
    if ctx.tools is None:
        http = app.state.native_tools_http
        ctx.tools = ToolAdapter(
            list(config.tool_specs),
            tools_url=_base(http),
            api_key=ctx.model_token or "",
            http=http,
            skills=skills_local.index(config.skill_index),
            skill_files=config.skills,
        )
    return ctx


def task_step[F: Callable[..., Coroutine[Any, Any, Any]]](fn: F) -> F:
    """`durable.step`, run with the task's context: the step's first argument is the task
    id, resolved afresh each time the step runs (a redeploy, a rotated secret or a restart
    in between are all seen)."""
    return _task_step(fn, ending=False)


def ending_step[F: Callable[..., Coroutine[Any, Any, Any]]](fn: F) -> F:
    """`task_step` for a step that ends a task or an item (`task_error`, `research_fail`,
    a batch's `item_fail` and `item_skip`): they need only the task store, so when the
    task's context can't be resolved (a sealed token that won't open after a secret key
    change, a build that can't be read) they run with `store_context`, and the task never
    stays `running`."""
    return _task_step(fn, ending=True)


def _task_step[F: Callable[..., Coroutine[Any, Any, Any]]](fn: F, *, ending: bool) -> F:
    async def body(task_id: str, *args: Any, **kwargs: Any) -> Any:
        found = _CTX.get()
        if found is not None and found.task_id == task_id:
            return await fn(task_id, *args, **kwargs)
        try:
            ctx = await task_context(durable.app(), task_id)
        except Exception:
            if not ending:
                raise
            log.warning("a task's context couldn't be resolved: ending it with its store only")
            ctx = await store_context(durable.app(), task_id)
        token = _CTX.set(ctx)
        try:
            return await fn(task_id, *args, **kwargs)
        finally:
            _CTX.reset(token)

    durable._same_names(body, fn)
    return durable.step(body)  # type: ignore[return-value]


async def store_context(app: Any, task_id: str) -> TaskCtx:
    """The task's context with its store only: no build, model or secrets. Raises
    LookupError when there's no such task (nothing is left to end)."""
    found = await durable._row(app, task_id)
    if found is None:
        raise LookupError(messages.TASK_NOT_FOUND)
    task, owner_id = found
    ctx = TaskCtx(
        task.id, durable.scope_of(task), owner_id, task.build_id, durable.store_of(app, task)
    )
    ctx.tools = ToolAdapter([])
    return ctx


def _spec() -> TaskSpec:
    return spec_of(current().config)


def _config_prompt() -> str:
    config = current().config
    return config.prompt if config is not None else ""


PAST_LIMITS = frozenset({"finish", "write_note"})  # still run once a limit is reached
MAX_CALLS_PER_TURN = 12  # tool calls run from one model turn (keeps step outputs small)
MAX_NAME = 64
FINALISE = (
    "This task has reached its limit, so you can't use tools any more. Write the best "
    "answer you can now from your plan and notes, and say what you couldn't check."
)
APPROVAL_POLL_S = 30  # between checks on an approval the task is waiting for
APPROVAL_FINAL = frozenset({"rejected", "expired", "done"})
WAITING = "Waiting for approval"
BROWSER_POLL_S = 15  # between checks on a browser job the task is waiting for
BROWSER_FINAL = frozenset({"done", "error", "stopped"})
BROWSER_WAITING = "Waiting for the browser job"
BROWSER_NEEDS_YOU = "Waiting for you to take over in the live view"
BROWSER_LOST = "The browser job couldn't be checked."
FINALISE_JSON = " Reply with only the JSON result."


# ---- the workflow


@workflow
async def research_task(task_id: str) -> str:
    """Model turns and tool calls until `finish`, a limit, a cancel or an error. Returns
    the task's final status. An unexpected error (a bug, a broken store) ends the task
    `failed`; a cancel is not caught here (DBOS and asyncio raise it as a BaseException)."""
    try:
        return await _research(task_id)
    except Exception:  # noqa: BLE001  (the task must end: never left `running`)
        return await task_error(task_id)


async def _research(task_id: str) -> str:
    begun = await research_begin(task_id)
    if "halt" in begun:
        return begun["halt"]
    end = await turn_loop(
        "",
        lambda key: research_turn(task_id, key),
        lambda turn_id, key, i: research_tool(task_id, turn_id, key, i),
        lambda key, what: wait_for_job(task_id, key, what),
    )
    if "halt" in end:
        return await _stop(task_id, end)
    if "ended" in end:
        return end["ended"]
    if "failed" in end:
        return await research_fail(task_id, end["failed"])
    return "succeeded"


async def turn_loop(
    base: str,
    turn: Callable[[str], Awaitable[dict[str, Any]]],
    tool: Callable[[int, str, int], Awaitable[dict[str, Any]]],
    wait: Callable[[str, dict[str, str]], Awaitable[dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """The loop of a research task or a batch item (called from its workflow body): one
    `turn` step, then one `tool` step per tool call it asked for, until one of them ends
    it. Step keys are `{base}turn{n}`, `{base}turn{n}:retry` and `{base}turn{n}:tool{i}`.
    Returns `{halt}` (a limit, a cancel...), `{ended}` (ended inside a step),
    `{finished: true}` or `{failed: sentence}` (no usable reply, twice). A tool call that
    came back `approval_required` (or started a browser job) is waited on with
    `wait(key, {kind, id})` (durably, in this body) before the next one."""
    n, retry = 0, False
    while True:
        key = f"{base}turn{n}:retry" if retry else f"{base}turn{n}"
        out = await turn(key)
        if "halt" in out or "ended" in out:
            return out
        if "empty" in out:  # no text and no tool call: tried once more as a new step
            if retry:
                return {"failed": out["empty"]}
            retry = True
            continue
        retry = False
        if out["finished"]:
            return {"finished": True}
        limit: dict[str, Any] | None = None
        for i in range(len(out["tool_calls"])):
            done = await tool(out["turn_id"], f"{base}turn{n}:tool{i}", i)
            if wait is not None and done.get("wait"):
                waited = await wait(f"{base}turn{n}:tool{i}", done["wait"])
                if "halt" in waited:
                    return waited
            if done.get("finished"):
                return {"finished": True}
            if "halt" in done:
                if done["halt"] != "limit":
                    return done
                limit = done  # the turn's later `finish` (or note) still runs
        if limit:
            return limit
        n += 1


async def _stop(task_id: str, halt: dict[str, Any]) -> str:
    """A limit gets one final step for the partial result; a cancel (or any other end set
    from outside) stops as it is."""
    if halt["halt"] == "limit":
        return await research_finalise(task_id, halt["reason"])
    return halt["halt"]


# ---- whose turns a step runs


class Scope:
    """The research task's turns. `batch.Item` is a batch item's: same steps, its own
    context, tools, limits and ending."""

    index: int | None = None  # a batch item's index
    base = ""  # its step keys' prefix

    def __init__(self, task: Task) -> None:
        self.task = task

    async def halt(self, name: str | None = None) -> dict[str, Any] | None:
        """Why no model call (or call of tool `name`) may start now: the task ended, or a
        limit is reached. `finish` and `write_note` still run past a limit, so an answer
        given in the turn that crossed it is kept."""
        task = self.task
        if task.status in TERMINAL:
            await _ended(task)  # an earlier run may have been cut off before its event
            return {"halt": task.status}
        if await aged_out(current().store, task, clock()):
            await _end(task.id, "interrupted", error=messages.EXPIRED)
            return {"halt": "interrupted"}
        if name in PAST_LIMITS:
            return None
        reason = _limit(task)
        return {"halt": "limit", "reason": reason} if reason else None

    def own_tools(self) -> list[dict[str, Any]]:
        schema = _snapshot(self.task).get("output_schema", _spec().output_schema)
        return internal_tools.specs_for(_output(self.task), schema)

    async def context(self) -> tuple[str, list[dict[str, Any]]]:
        store, task = current().store, self.task
        plan = await store.plan(task.id)
        notes = _as_dicts(await store.notes(task.id))
        turns = await store.exchanges(task.id, "turn", FULL_EXCHANGES)
        addendum, msgs = build_context(_task_text(task), plan, notes, turns)
        return (
            f"{_prompt(task).rstrip()}\n\n{addendum}{SYSTEM_SUFFIX}{current().tools.skills_text}",
            msgs,
        )

    async def finished(self, result: Any) -> None:
        await _end(self.task.id, "succeeded", result=result)

    async def model_failed(self, e: ModelError) -> str:
        return await _model_failed(self.task, e)

    def event(self, data: dict[str, Any]) -> dict[str, Any]:
        return data if self.index is None else {"item": self.index} | data


# ---- steps


@task_step
async def research_begin(task_id: str) -> dict[str, Any]:
    return await begin(task_id)


@task_step
async def research_turn(task_id: str, key: str) -> dict[str, Any]:
    return await run_turn(Scope(await _task(task_id)), key)


@task_step
async def research_tool(task_id: str, turn_id: int, key: str, index: int) -> dict[str, Any]:
    return await run_tool(Scope(await _task(task_id)), turn_id, key, index)


async def begin(task_id: str) -> dict[str, Any]:
    """Set the task `running` (once). `halt` when it already ended (cancelled while queued),
    or when it is a day old (it ends `interrupted`, a batch's items `skipped`)."""
    d = current()
    store = d.store
    task = await _task(task_id)
    if task.status not in TERMINAL and await aged_out(store, task, clock()):
        if task.shape == "batch":
            await store.end_batch_items(task_id)
        await _end(task_id, "interrupted", error=messages.EXPIRED)
    if task.status in TERMINAL or not await store.set_status(task_id, "running"):
        ended = await _task(task_id)
        await _ended(ended)
        return {"halt": ended.status}
    await store.append_event(task_id, "status", {"status": "running"}, key="status:running")
    return {}


async def run_turn(scope: Scope, key: str) -> dict[str, Any]:
    """One model turn (a step's body). Returns `{turn_id, tool_calls: [{id, name}],
    finished}`, or `halt` (checked before calling), `empty` (a reply with nothing usable)
    or `ended` (it ended here: a model error)."""
    d, task = current(), scope.task
    if halt := await scope.halt():
        return halt
    saved = await d.store.find_turn(task.id, key)
    if saved is not None:  # an earlier run of this step got the reply (and counted it)
        turn_id, blocks, stop = saved.id, saved.messages["content"], saved.messages["stop"]
    else:
        system, msgs = await scope.context()
        offered = _plan_tools(task) + scope.own_tools()
        started = time.time()
        try:
            blocks, usage, stop = await with_model_retries(
                lambda: d.model.complete(system, msgs, tools=offered)
            )
        except ModelError as e:
            await add(scope, started)
            return {"ended": await scope.model_failed(e)}
        await add(scope, started, usage)
        turn_id = await d.store.save_turn(
            task.id, key, {"kind": "model", "content": blocks, "stop": stop}
        )
    uses = [b for b in blocks if b["type"] == "tool_use"][:MAX_CALLS_PER_TURN]
    if not uses:
        try:
            text = text_of(blocks, stop)
        except ModelError as e:
            return {"empty": str(e)[:300]}
        if _output(task) == "json":  # JSON is only ever taken from `finish`
            return {"empty": messages.NO_FINISH}
        await scope.finished(text)
        return {"turn_id": turn_id, "tool_calls": [], "finished": True}
    calls = [{"id": str(b["id"])[:MAX_NAME], "name": str(b["name"])[:MAX_NAME]} for b in uses]
    return {"turn_id": turn_id, "tool_calls": calls, "finished": False}


async def run_tool(scope: Scope, turn_id: int, key: str, index: int) -> dict[str, Any]:
    """Run the turn's `index`-th tool call (a step's body). Returns `{ok}`,
    `{finished: true}` or `halt`."""
    d, task = current(), scope.task
    turn = await d.store.turn(turn_id)
    assert turn is not None
    use = [b for b in turn.messages["content"] if b["type"] == "tool_use"][index]
    if halt := await scope.halt(str(use["name"])):
        return halt
    own = scope.own_tools()
    started = time.time()
    if use["name"] in {s["name"] for s in own}:
        finish_spec = next(s for s in own if s["name"] == "finish")
        done = await internal_tools.run(
            d.store, task.id, key, use["name"], use["input"], finish_spec
        )
        await _exchange(task.id, key, use, done.ok, done.content)
        await add(scope, started)
        if done.finished:
            await scope.finished(done.result)
            return {"finished": True}
        return {"ok": done.ok}
    name = str(use["name"])[:MAX_NAME]
    saved = await d.store.find_turn(task.id, key)
    if saved is not None:  # an earlier run of this step saved the exchange: it happened
        ok = bool(saved.messages.get("ok"))
        data = scope.event({"name": name, "ok": ok})
        await d.store.append_event(task.id, "tool_call", data, key=key)
        if what := _marker(saved.messages):  # still waiting on it
            return {"ok": ok, "wait": what}
        return {"ok": ok}
    if name in skills_local.NAMES and (
        await d.store.skill_calls(task.id, f"{scope.base}turn") >= skills_local.MAX_SKILL_CALLS
    ):  # a run's skill calls: the research task's, or this batch item's
        out = Outcome(ok=True, result={"text": skills_local.TOO_MANY}, called=False)
    else:
        out = await _call_tool(task, key, use, {t["name"] for t in _plan_tools(task)})
    content = json.dumps(out.result if out.ok else {"error": out.error}, ensure_ascii=False)
    if name not in skills_local.NAMES:  # a skill's is whole, and is the one with `<skill`
        if len(content) > MAX_RESULT_CHARS:
            content = content[:MAX_RESULT_CHARS] + TRUNCATED
        content = neutralise(content)
    waiting = _waiting_on(str(use["name"]), out)
    await _exchange(task.id, key, use, out.ok, content, waiting=waiting)
    await add(scope, started, tool_calls=int(out.called), cost=out.cost_usd)
    data: dict[str, Any] = {"name": name, "ok": out.ok}
    if out.error is not None:
        data["error"] = out.error
    data["urls"] = source_urls(use["name"], use["input"], out) if out.ok else []
    await d.store.append_event(task.id, "tool_call", scope.event(data), key=key)
    return {"ok": out.ok, "wait": waiting} if waiting else {"ok": out.ok}


def _waiting_on(name: str, out: Outcome) -> dict[str, str] | None:
    """What a finished tool call is waiting on: an approval (`approval_required`) or a
    browser job that just started, as `{kind, id}`; else None."""
    if not out.ok:
        return None
    if aid := approval_id(out.result):
        return {"kind": "approval", "id": aid}
    if rid := browser_run_id(name, out.result):
        return {"kind": "browser", "id": rid}
    return None


def _marker(record: dict[str, Any]) -> dict[str, str] | None:
    """The wait a stored exchange is still holding, as `{kind, id}`, else None."""
    wait = record.get("wait")
    return wait if isinstance(wait, dict) and wait.get("id") else None


async def wait_for_job(
    task_id: str, key: str, what: dict[str, str], index: int | None = None
) -> dict[str, Any]:
    """Inside a workflow: wait, durably, for the approval or browser job the tool call at
    step `key` is waiting on. Checks every APPROVAL_POLL_S / BROWSER_POLL_S (a
    `durable.sleep` between checks, so a restart carries on waiting) until it is over; then
    the stored exchange holds its result. Returns `{}`, or `halt` when the task ended
    meanwhile (a stop ends the wait). The wait is outside every step, so it never counts
    toward the task's time limit or its age; a `waiting` event records how long it took."""
    poll_s = BROWSER_POLL_S if what["kind"] == "browser" else APPROVAL_POLL_S
    n = 0
    while True:
        out = await job_poll(task_id, key, what, index, n)
        if "halt" in out:
            return out
        if out["final"]:
            await job_waited(task_id, key, index, n * poll_s, what["kind"])
            return {}
        await sleep(poll_s)
        n += 1


@task_step
async def job_poll(
    task_id: str, key: str, what: dict[str, str], index: int | None, n: int
) -> dict[str, Any]:
    """One check on an approval or browser job. Returns `{final: bool}` (when final, the
    exchange saved at `key` now holds the result: item results stay in the store, not in
    this output), or `halt` when the task ended or is a day old."""
    d = current()
    task = await _task(task_id)
    if task.status in TERMINAL:
        return {"halt": task.status}
    saved = await d.store.find_turn(task_id, key)
    if saved is None or _marker(saved.messages) is None:
        return {"final": True}  # already resolved by an earlier run of this step
    browser = what["kind"] == "browser"
    if n == 0:
        if browser:
            data = {"message": BROWSER_WAITING, "run_id": what["id"]}
        else:
            data = {"message": WAITING, "approval_id": what["id"]}
        if index is not None:
            data["item"] = index
        await d.store.append_event(task_id, "waiting", data, key=f"{key}:waiting")
    if browser:
        result = await _browser_result(task_id, key, what["id"], index)
        final = result.get("status") in BROWSER_FINAL
    else:
        out = await d.tools.invoke("approval_status", {"approval_id": what["id"]}, task_id)
        result = out.result if out.ok and isinstance(out.result, dict) else {}
        if not out.ok and not out.called:  # the agent can't check: don't wait for ever
            result = {"status": "expired", "message": "That approval expired."}
        final = result.get("status") in APPROVAL_FINAL
    if not final:
        return {"final": False}  # still waiting (or the check failed: try again)
    content = json.dumps(result, ensure_ascii=False)
    if len(content) > MAX_RESULT_CHARS:
        content = content[:MAX_RESULT_CHARS] + TRUNCATED
    content = neutralise(content)
    record = {k: v for k, v in saved.messages.items() if k != "wait"}
    record["content"] = content
    record["ok"] = result.get("status") == "done"
    await d.store.update_turn(task_id, key, record)
    return {"final": True}


async def _browser_result(task_id: str, key: str, run_id: str, index: int | None) -> dict[str, Any]:
    """The browser job's status now. A job that needs a person is noted once (`needs`)."""
    d = current()
    out = await d.tools.invoke("browser_status", {"run_id": run_id}, task_id)
    if not out.ok and not out.called:  # the agent can't check: don't wait for ever
        return {"status": "error", "error": BROWSER_LOST}
    result = out.result if out.ok and isinstance(out.result, dict) else {}
    if result.get("needs") == "you":
        data: dict[str, Any] = {"message": BROWSER_NEEDS_YOU, "run_id": run_id}
        if index is not None:
            data["item"] = index
        await d.store.append_event(task_id, "waiting", data, key=f"{key}:needs_you")
    return result


@task_step
async def job_waited(
    task_id: str, key: str, index: int | None, seconds: int, kind: str = "approval"
) -> None:
    """Record how long the task waited (excluded from its time limit)."""
    message = BROWSER_WAITING if kind == "browser" else WAITING
    data: dict[str, Any] = {"message": message, "waited_s": seconds}
    if index is not None:
        data["item"] = index
    await current().store.append_event(task_id, "waiting", data, key=f"{key}:waited")


@task_step
async def research_finalise(task_id: str, reason: str) -> str:
    """A limit was reached: ask the model once, with no tools, for the best result from the
    plan and notes, then end `stopped` with the limit's sentence and that result."""
    d = current()
    task = await _task(task_id)
    if task.status in TERMINAL:
        await _ended(task)
        return task.status
    await d.store.append_event(task_id, "limit", {"reason": reason}, key="limit")
    notes = await d.store.notes(task_id)
    _, msgs = build_context(_task_text(task), await d.store.plan(task_id), _as_dicts(notes), [])
    json_output = _output(task) == "json"
    msgs[0]["content"].append({"type": "text", "text": FINALISE + (FINALISE_JSON * json_output)})
    started = time.time()
    result: Any
    try:
        blocks, usage, stop = await with_model_retries(
            lambda: d.model.complete(_prompt(task) + SYSTEM_SUFFIX, msgs)
        )
        await add(Scope(task), started, usage)
        result = text_of(blocks, stop)
        if json_output:
            result = _json_or_text(result)
    except ModelError:
        await add(Scope(task), started)
        result = notes_report(notes)
    await _end(task_id, "stopped", error=reason, result=result)
    return "stopped"


@ending_step
async def research_fail(task_id: str, error: str) -> str:
    """End `failed` with `error`; the notes stay, and are the result."""
    notes = await current().store.notes(task_id)
    await _end(task_id, "failed", error=error, result=notes_report(notes) if notes else None)
    return "failed"


@ending_step
async def task_error(task_id: str) -> str:
    """The workflow (research or batch) hit an unexpected error: end the task `failed`
    with UNEXPECTED, its final event and its webhook. A batch's unfinished items become
    `skipped` first, so its result counts them; a research task keeps its notes."""
    store = current().store
    task = await store.get(task_id)
    if task is None:
        return "failed"
    if task.shape == "batch":
        if task.status not in TERMINAL or await store.has_unfinished_items(task_id):
            await store.end_batch_items(task_id)
        await _end(task_id, "failed", error=messages.UNEXPECTED)
    else:
        notes = await store.notes(task_id)
        result = notes_report(notes) if notes else None
        await _end(task_id, "failed", error=messages.UNEXPECTED, result=result)
    return (await _task(task_id)).status


# ---- webhooks


@workflow
async def deliver_webhook(task_id: str, event: str) -> str:
    """Tell the caller the task ended `event`: up to 7 attempts, the first at once, then
    after 30 s, 2 min, 10 min, 1 h, 6 h and 24 h, until one is answered 2xx. Started once
    per ending by `durable.start_webhook` (workflow ID `{task_id}:webhook:{event}`).
    Returns `done`, `gone` (nothing to send to, or no secret to sign with) or `gave_up`."""
    for attempt in range(1, webhooks.ATTEMPTS + 1):
        outcome = await webhook_attempt(task_id, event, attempt)
        if outcome != "retry":
            return outcome
        if attempt < webhooks.ATTEMPTS:
            await sleep(webhooks.BACKOFF_S[attempt - 1])
    return "gave_up"


@step
async def webhook_attempt(task_id: str, event: str, attempt: int) -> str:
    """One attempt, recorded in `native_webhook_deliveries`. The destination is checked again
    each time (a name can start to resolve to a private address): a refused attempt sends
    nothing and is recorded with no status. The secret is the agent's, unsealed for this
    attempt only (`durable.delivery_ctx`, which reads no build): it never reaches the
    journal, an event or a log. Any other failure to resolve it (a database that is briefly
    away) sends nothing and is tried again on the backoff schedule.
    `done`, `retry` or `gone`."""
    from zerolag.agents.router import Unreadable

    try:
        d = await durable.delivery_ctx(durable.app(), task_id)
    except LookupError:
        return "gone"
    except Unreadable:
        log.warning("a task's webhook secret couldn't be opened: its webhook isn't sent")
        return "gone"
    except Exception:  # noqa: BLE001  (no detail logged: it may carry the secret)
        log.warning("a task's webhook couldn't be prepared: it is tried again later")
        return "retry"
    task = await d.store.get(task_id)
    secret = d.webhook_secret
    if task is None or not task.webhook_url or not secret:
        return "gone"
    webhook_id = f"{task_id}:{event}"
    body = webhooks.body_of(task, d.public_url)
    timestamp = int(time.time())
    try:
        signature = webhooks.sign(secret, webhook_id, timestamp, body)
    except ValueError:  # the secret isn't base64: nothing can be signed
        await d.store.add_delivery(task_id, event, webhook_id, attempt, None, None)
        return "gone"
    headers = {
        "webhook-id": webhook_id,
        "webhook-timestamp": str(timestamp),
        "webhook-signature": signature,
    }
    sent = await webhooks.post(
        task.webhook_url,
        body,
        headers,
        resolver=webhook_resolver,
        client_factory=webhook_client,
    )
    ok = sent.status_code is not None and 200 <= sent.status_code < 300
    last = attempt >= webhooks.ATTEMPTS
    next_at = None if ok or last else clock() + timedelta(seconds=webhooks.BACKOFF_S[attempt - 1])
    await d.store.add_delivery(task_id, event, webhook_id, attempt, sent.status_code, next_at)
    return "done" if ok else "retry"


# ---- helpers (called inside steps only)


async def _task(task_id: str) -> Task:
    task = await current().store.get(task_id)
    if task is None:
        raise LookupError("That task doesn't exist.")
    return task


def _limit(task: Task) -> str | None:
    """The sentence of the task's first limit reached, else None."""
    usage = TaskUsage(
        task.tokens_in, task.tokens_out, task.cost_usd, task.tool_calls, task.running_s
    )
    return stop_reason(usage, _limits(task))


def _snapshot(task: Task) -> dict[str, Any]:
    return task.plan_snapshot or {}


def _limits(task: Task) -> Limits:
    limits = _snapshot(task).get("limits")
    return Limits(**limits) if limits else _spec().limits


def _output(task: Task) -> str:
    return _snapshot(task).get("output") or _spec().output


def _prompt(task: Task) -> str:
    return _snapshot(task).get("prompt") or _config_prompt()


def _task_text(task: Task) -> str:
    return task.input if isinstance(task.input, str) else json.dumps(task.input)


def _plan_tools(task: Task) -> list[dict[str, Any]]:
    """The plan's tools: the snapshot's that the current build still has (spec §6.3): its
    gateway token follows the deployed build."""
    snap = _snapshot(task)
    config = current().config
    specs = list(config.tool_specs) if config is not None else []
    current_tools = [t for t in specs if t["name"] not in internal_tools.NAMES]
    allowed = set(snap.get("tools", [t["name"] for t in current_tools]))
    return [
        {"name": t["name"], "description": t["description"], "input_schema": t["input_schema"]}
        for t in current_tools
        if t["name"] in allowed
    ] + current().tools.skill_specs  # the packed skills: always on, outside the plan's tools


def _as_dicts(notes: list[TaskNote]) -> list[dict[str, Any]]:
    return [{"text": n.text, "sources": list(n.sources or [])} for n in notes]


async def _call_tool(task: Task, key: str, use: dict[str, Any], allowed: set[str]) -> Outcome:
    """Call a plan tool. A tool that isn't safe to repeat gets the unknown-outcome guard: a
    durable `started:{key}` marker is written before the call, and a run of this step that
    finds the marker without the call's `tool_call` event (an earlier run was cut off) says
    the outcome is unknown instead of calling the tool again (the step writes that event
    last, after the call's result and usage)."""
    name = str(use["name"])
    if name not in allowed:
        return Outcome(ok=False, error=f"There's no tool called {name[:MAX_NAME]}.", called=False)
    tool = registry.REGISTRY.get(name)
    if tool is not None and not tool.repeatable:
        store = current().store
        if await store.event_seq(task.id, f"started:{key}") is not None:
            return Outcome(ok=False, error=messages.UNKNOWN_OUTCOME, called=False)
        data = {"name": name[:MAX_NAME], "status": "started"}
        await store.append_event(task.id, "marker", data, key=f"started:{key}")
    return await current().tools.invoke(name, use["input"], task.id)


async def _exchange(
    task_id: str,
    key: str,
    use: dict[str, Any],
    ok: bool,
    content: str,
    *,
    waiting: dict[str, str] | None = None,
) -> None:
    """Store one tool exchange (what the context shows back to the model). `waiting` marks
    one still waiting for a person's decision or a browser job (see `wait_for_job`)."""
    record: dict[str, Any] = {"kind": "tool", "tool_use": use, "ok": ok, "content": content}
    if waiting:
        record["wait"] = waiting
    await current().store.save_turn(task_id, key, record)


async def add(
    scope: Scope,
    started: float,
    usage: Usage | None = None,
    *,
    tool_calls: int = 0,
    cost: float = 0.0,
) -> None:
    """Add a step's running time (from `started`, epoch seconds), and a model call's tokens
    and cost (priced per call), to the task; a batch item's also to the item. Items run at
    once, so the task counts their overlapping time once."""
    d = current()
    if usage is not None:
        cost += cost_of(usage, _spec().prices)
    tokens_in, tokens_out = (usage.input_tokens, usage.output_tokens) if usage else (0, 0)
    end = time.time()
    await d.store.add_usage(
        scope.task.id,
        tokens_in=tokens_in,
        tokens_out=tokens_out,
        cost_usd=cost,
        tool_calls=tool_calls,
        running_s=end - started,
        window=None if scope.index is None else (started, end),
    )
    if scope.index is not None:
        await d.store.add_item_usage(
            scope.task.id,
            scope.index,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            cost_usd=cost,
            tool_calls=tool_calls,
            running_s=end - started,
        )


async def _model_failed(task: Task, e: ModelError) -> str:
    """After retries: the daily cap or the agents' share (a 429 not to retry) ends the task
    `stopped` with the gateway's sentence and the notes as the result, with no more model
    calls; any other error ends it `failed`."""
    notes = await current().store.notes(task.id)
    if e.status_code == 429 and not e.retryable:
        sentence = str(e).partition("): ")[2] or str(e)  # without "The model call failed"
        await _end(task.id, "stopped", error=sentence, result=notes_report(notes))
        return "stopped"
    await _end(task.id, "failed", error=str(e), result=notes_report(notes) if notes else None)
    return "failed"


async def _end(task_id: str, status: str, *, error: str | None = None, result: Any = None) -> None:
    """Set the final status, then its `status` event and webhook (`_ended`). Run again on a
    task that has already ended (a step re-run after a stop between the two writes, or an
    ending decided elsewhere meanwhile), it writes what is missing for the ending it finds."""
    await current().store.set_status(task_id, status, error=error, result=result)
    task = await _task(task_id)
    if task.status in TERMINAL:
        await _ended(task)


async def _ended(task: Task) -> None:
    """For an ended task: its final `status` event, from its row (so a re-run writes the same
    data, and once: `status:end` is its key), then its webhook (started once). Every path
    that finds its task ended calls this, so a stop between the status and the event never
    leaves a task without either."""
    await current().store.append_event(task.id, "status", durable.end_data(task), key=END_KEY)
    await durable.start_webhook(durable.app(), current(), task.id, task.status)


def notes_report(notes: list[TaskNote]) -> str:
    """The notes as a report, with their sources: the partial result when the model can't
    be asked for one."""
    if not notes:
        return messages.NOTHING_YET
    lines = ["## Notes so far", ""] + [f"- {' '.join(n.text.split())}" for n in notes]
    sources = list(dict.fromkeys(u for n in notes for u in (n.sources or [])))
    if sources:
        lines += ["", "## Sources", ""] + [f"- {u}" for u in sources]
    return "\n".join(lines)


def _json_or_text(text: str) -> Any:
    body = text.strip().removeprefix("```json").removeprefix("```").removesuffix("```")
    try:
        return json.loads(body)
    except ValueError:
        return text
