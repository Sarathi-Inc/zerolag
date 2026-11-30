"""The task workflows, declared with `durable.workflow` and `durable.step`.

main.py imports this module at the top, so every workflow is declared before
`Durable.launch()` registers them with DBOS. A workflow's name is its function's name and
is kept in DBOS's journal: never rename one within a template major, and keep the order and
kind of its steps replayable by older journals.

`research_task`: each loop iteration is one model turn (a step), then one step per tool
call it asked for (internal tools too). Every step first checks the task: a cancel or a
reached limit ends the loop before any model or tool call. Step outputs are small (IDs,
counts, a short sentence); turns, tool results and notes live in the task store, and every
event a step writes carries a key derived from the step's key, so a step run again after a
crash writes no event twice.

The batch workflow arrives in a later step.
"""

import json
import time
from typing import Any

from . import internal_tools, messages
from .context import build_context
from .durable import current, step, workflow
from .limits import Limits, stop_reason
from .model import ModelError, Usage, text_of
from .retry import cost_of, with_model_retries
from .taskstore import TERMINAL, Task, TaskNote, TaskUsage
from .tools import MAX_RESULT_CHARS, SYSTEM_SUFFIX, TRUNCATED, Outcome, source_urls
from .zltools import registry

ALL_TURNS = 100_000  # every stored turn: the context keeps only a few in full
MAX_CALLS_PER_TURN = 12  # tool calls run from one model turn (keeps step outputs small)
MAX_NAME = 64
FINALISE = (
    "This task has reached its limit, so you can't use tools any more. Write the best "
    "answer you can now from your plan and notes, and say what you couldn't check."
)
FINALISE_JSON = " Reply with only the JSON result."


# ---- the workflow


@workflow
async def research_task(task_id: str) -> str:
    """Model turns and tool calls until `finish`, a limit, a cancel or an error. Returns
    the task's final status."""
    begun = await research_begin(task_id)
    if "halt" in begun:
        return begun["halt"]
    n, retry = 0, False
    while True:
        key = f"turn{n}:retry" if retry else f"turn{n}"
        turn = await research_turn(task_id, key)
        if "halt" in turn:
            return await _stop(task_id, turn)
        if "ended" in turn:
            return turn["ended"]
        if "empty" in turn:  # no text and no tool call: tried once more as a new step
            if retry:
                return await research_fail(task_id, turn["empty"])
            retry = True
            continue
        retry = False
        if turn["finished"]:
            return "succeeded"
        for i in range(len(turn["tool_calls"])):
            out = await research_tool(task_id, turn["turn_id"], f"turn{n}:tool{i}", i)
            if "halt" in out:
                return await _stop(task_id, out)
            if out.get("finished"):
                return "succeeded"
        n += 1


async def _stop(task_id: str, halt: dict[str, Any]) -> str:
    """A limit gets one final step for the partial result; a cancel (or any other end set
    from outside) stops as it is."""
    if halt["halt"] == "limit":
        return await research_finalise(task_id, halt["reason"])
    return halt["halt"]


# ---- steps


@step
async def research_begin(task_id: str) -> dict[str, Any]:
    store = current().store
    task = await _task(task_id)
    if task.status in TERMINAL or not await store.set_status(task_id, "running"):
        return {"halt": (await _task(task_id)).status}  # e.g. cancelled while queued
    await store.append_event(task_id, "status", {"status": "running"}, key="status:running")
    return {}


@step
async def research_turn(task_id: str, key: str) -> dict[str, Any]:
    """One model turn. Returns `{turn_id, tool_calls: [{id, name}], finished}`, or `halt`
    (checked before calling), `empty` (a reply with nothing usable) or `ended` (the task
    ended here: a text answer, or a model error)."""
    d = current()
    task = await _task(task_id)
    if halt := _halt(task):
        return halt
    saved = await d.store.find_turn(task_id, key)
    if saved is not None:  # an earlier run of this step got the reply (and counted it)
        turn_id, blocks, stop = saved.id, saved.messages["content"], saved.messages["stop"]
    else:
        plan_tools, own = _offered(task)
        system, msgs = await _context(task)
        started = time.monotonic()
        try:
            blocks, usage, stop = await with_model_retries(
                lambda: d.model.complete(system, msgs, tools=plan_tools + own)
            )
        except ModelError as e:
            await _add(task_id, started)
            return {"ended": await _model_failed(task, e)}
        await _add(task_id, started, usage)
        turn_id = await d.store.save_turn(
            task_id, key, {"kind": "model", "content": blocks, "stop": stop}
        )
    uses = [b for b in blocks if b["type"] == "tool_use"][:MAX_CALLS_PER_TURN]
    if not uses:
        try:
            text = text_of(blocks, stop)
        except ModelError as e:
            return {"empty": str(e)[:300]}
        if _output(task) == "json":  # JSON is only ever taken from `finish`
            return {"empty": messages.NO_FINISH}
        await _end(task_id, "succeeded", result=text)
        return {"turn_id": turn_id, "tool_calls": [], "finished": True}
    calls = [{"id": str(b["id"])[:MAX_NAME], "name": str(b["name"])[:MAX_NAME]} for b in uses]
    return {"turn_id": turn_id, "tool_calls": calls, "finished": False}


@step
async def research_tool(task_id: str, turn_id: int, key: str, index: int) -> dict[str, Any]:
    """Run the turn's `index`-th tool call (`key` is `turn{n}:tool{i}`). Returns `{ok}`,
    `{finished: true}` or `halt`."""
    d = current()
    task = await _task(task_id)
    if halt := _halt(task):
        return halt
    turn = await d.store.turn(turn_id)
    assert turn is not None
    use = [b for b in turn.messages["content"] if b["type"] == "tool_use"][index]
    plan_tools, own = _offered(task)
    started = time.monotonic()
    if use["name"] in internal_tools.NAMES:
        finish_spec = next(s for s in own if s["name"] == "finish")
        done = await internal_tools.run(
            d.store, task_id, key, use["name"], use["input"], finish_spec
        )
        await _exchange(task_id, key, use, done.ok, done.content)
        await _add(task_id, started)
        if done.finished:
            await _end(task_id, "succeeded", result=done.result)
            return {"finished": True}
        return {"ok": done.ok}
    if await d.store.event_seq(task_id, key) is not None:  # an earlier run finished it
        saved = await d.store.find_turn(task_id, key)
        return {"ok": bool(saved and saved.messages.get("ok"))}
    out = await _call_tool(task, key, use, {t["name"] for t in plan_tools})
    content = json.dumps(out.result if out.ok else {"error": out.error}, ensure_ascii=False)
    if len(content) > MAX_RESULT_CHARS:
        content = content[:MAX_RESULT_CHARS] + TRUNCATED
    await _exchange(task_id, key, use, out.ok, content)
    await _add(task_id, started, tool_calls=int(out.called), cost=out.cost_usd)
    data: dict[str, Any] = {"name": str(use["name"])[:MAX_NAME], "ok": out.ok}
    if out.error is not None:
        data["error"] = out.error
    data["urls"] = source_urls(use["name"], use["input"], out) if out.ok else []
    await d.store.append_event(task_id, "tool_call", data, key=key)
    return {"ok": out.ok}


@step
async def research_finalise(task_id: str, reason: str) -> str:
    """A limit was reached: ask the model once, with no tools, for the best result from the
    plan and notes, then end `stopped` with the limit's sentence and that result."""
    d = current()
    task = await _task(task_id)
    if task.status in TERMINAL:
        return task.status
    await d.store.append_event(task_id, "limit", {"reason": reason}, key="limit")
    notes = await d.store.notes(task_id)
    _, msgs = build_context(_task_text(task), await d.store.plan(task_id), _as_dicts(notes), [])
    json_output = _output(task) == "json"
    msgs[0]["content"].append({"type": "text", "text": FINALISE + (FINALISE_JSON * json_output)})
    started = time.monotonic()
    result: Any
    try:
        blocks, usage, stop = await with_model_retries(
            lambda: d.model.complete(_prompt(task) + SYSTEM_SUFFIX, msgs)
        )
        await _add(task_id, started, usage)
        result = text_of(blocks, stop)
        if json_output:
            result = _json_or_text(result)
    except ModelError:
        await _add(task_id, started)
        result = notes_report(notes)
    await _end(task_id, "stopped", error=reason, result=result)
    return "stopped"


@step
async def research_fail(task_id: str, error: str) -> str:
    """End `failed` with `error`; the notes stay, and are the result."""
    notes = await current().store.notes(task_id)
    await _end(task_id, "failed", error=error, result=notes_report(notes) if notes else None)
    return "failed"


# ---- helpers (called inside steps only)


async def _task(task_id: str) -> Task:
    task = await current().store.get(task_id)
    if task is None:
        raise LookupError("That task doesn't exist.")
    return task


def _halt(task: Task) -> dict[str, Any] | None:
    """Why no model or tool call may start now: the task ended (cancelled by the API, or
    interrupted), or a limit is reached."""
    if task.status in TERMINAL:
        return {"halt": task.status}
    usage = TaskUsage(
        task.tokens_in, task.tokens_out, task.cost_usd, task.tool_calls, task.running_s
    )
    reason = stop_reason(usage, _limits(task))
    return {"halt": "limit", "reason": reason} if reason else None


def _snapshot(task: Task) -> dict[str, Any]:
    return task.plan_snapshot or {}


def _limits(task: Task) -> Limits:
    limits = _snapshot(task).get("limits")
    return Limits(**limits) if limits else current().settings.task.limits


def _output(task: Task) -> str:
    return _snapshot(task).get("output") or current().settings.task.output


def _prompt(task: Task) -> str:
    return _snapshot(task).get("prompt") or current().settings.prompt


def _task_text(task: Task) -> str:
    return task.input if isinstance(task.input, str) else json.dumps(task.input)


def _offered(task: Task) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(the plan's tools, the internal tools). The plan's tools are the snapshot's that the
    current build still has (spec §6.3): its gateway token follows the deployed build."""
    settings = current().settings
    snap = _snapshot(task)
    current_tools = [t for t in settings.tools if t["name"] not in internal_tools.NAMES]
    allowed = set(snap.get("tools", [t["name"] for t in current_tools]))
    plan_tools = [
        {"name": t["name"], "description": t["description"], "input_schema": t["input_schema"]}
        for t in current_tools
        if t["name"] in allowed
    ]
    schema = snap.get("output_schema", settings.task.output_schema)
    return plan_tools, internal_tools.specs_for(_output(task), schema)


async def _context(task: Task) -> tuple[str, list[dict[str, Any]]]:
    store = current().store
    plan = await store.plan(task.id)
    notes = _as_dicts(await store.notes(task.id))
    turns = [t.messages for t in await store.turns(task.id, ALL_TURNS)]
    addendum, msgs = build_context(_task_text(task), plan, notes, turns)
    return f"{_prompt(task).rstrip()}\n\n{addendum}{SYSTEM_SUFFIX}", msgs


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
        await store.append_event(task.id, "tool_call", data, key=f"started:{key}")
    return await current().tools.invoke(name, use["input"], task.id)


async def _exchange(task_id: str, key: str, use: dict[str, Any], ok: bool, content: str) -> None:
    """Store one tool exchange (what the context shows back to the model)."""
    record = {"kind": "tool", "tool_use": use, "ok": ok, "content": content}
    await current().store.save_turn(task_id, key, record)


async def _add(
    task_id: str,
    started: float,
    usage: Usage | None = None,
    *,
    tool_calls: int = 0,
    cost: float = 0.0,
) -> None:
    """Add a step's running time, and a model call's tokens and cost (priced per call)."""
    d = current()
    if usage is not None:
        cost += cost_of(usage, d.settings.spec.get("prices"))
    await d.store.add_usage(
        task_id,
        tokens_in=usage.input_tokens if usage else 0,
        tokens_out=usage.output_tokens if usage else 0,
        cost_usd=cost,
        tool_calls=tool_calls,
        running_s=time.monotonic() - started,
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
    """Set the final status and its `status` event (once, even when the step runs again)."""
    store = current().store
    await store.set_status(task_id, status, error=error, result=result)
    if (await _task(task_id)).status == status:
        data = {"status": status} | ({"error": error} if error else {})
        await store.append_event(task_id, "status", data, key="status:end")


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
