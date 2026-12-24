"""Test-only task workflows, like the template's `tests/durability/noop_workflows.py`, on
Zerolag's DBOS. Importing this module (before `jobs.launch`) registers them.

`noop_task` reads `{"steps": n, "delay": seconds}` from the task's input and runs `n` steps.
Each step appends a `note` event (without a key, so a step that runs twice shows twice) and
then sleeps, which leaves time to stop DBOS mid-step. `"fail_at": i` makes step i raise, so
the workflow ends in ERROR.

`probe_batch_task` runs one `probe_batch_item` child per stored item, at most
`input["window"]` at once (`run_children`); each item sleeps `input["delay"]`. `PROBE` counts what really runs at once.
"""

import asyncio
from collections import Counter
from dataclasses import dataclass, field

from zerolag.agents.task import durable
from zerolag.agents.task.durable import current_attempt, step, workflow


@dataclass
class Probe:
    tasks: set[str] = field(default_factory=set)  # tasks between begin and end
    items: Counter[str] = field(default_factory=Counter)  # running items per task
    peak_items: int = 0
    peak_task_items: int = 0
    item_runs: Counter[str] = field(default_factory=Counter)  # "{task}:{i}" -> runs
    webhooks: list[tuple[str, str]] = field(default_factory=list)

    def reset(self) -> None:
        self.__init__()  # type: ignore[misc]

    def item_started(self, task_id: str, i: int) -> None:
        self.items[task_id] += 1
        self.item_runs[f"{task_id}:{i}"] += 1
        self.peak_items = max(self.peak_items, sum(self.items.values()))
        self.peak_task_items = max(self.peak_task_items, self.items[task_id])

    def item_ended(self, task_id: str) -> None:
        self.items[task_id] -= 1


PROBE = Probe()


async def _store(task_id: str):
    return (await durable.task_ctx(durable.app(), task_id)).store


@step
async def double(x: int) -> int:
    return 2 * x


@step
async def noop_begin(task_id: str) -> int:
    store = await _store(task_id)
    task = await store.get(task_id)
    await store.set_status(task_id, "running")
    PROBE.tasks.add(task_id)
    return int((task.input or {}).get("steps", 5))


@step
async def noop_step(task_id: str, i: int) -> int:
    store = await _store(task_id)
    task = await store.get(task_id)
    await store.append_event(task_id, "note", {"step": i, "attempt": current_attempt()})
    if (task.input or {}).get("fail_at") == i:
        raise RuntimeError("a bug")
    await asyncio.sleep(float((task.input or {}).get("delay", 0)))
    return i


@step
async def noop_end(task_id: str) -> str:
    store = await _store(task_id)
    await store.set_status(task_id, "succeeded", result={"ok": True})
    PROBE.tasks.discard(task_id)
    return "succeeded"


@workflow
async def noop_task(task_id: str) -> str:
    n = await noop_begin(task_id)
    for i in range(n):
        await noop_step(task_id, i)
    return await noop_end(task_id)


@step
async def probe_batch_begin(task_id: str) -> list[int]:
    store = await _store(task_id)
    task = await store.get(task_id)
    await store.set_status(task_id, "running")
    PROBE.tasks.add(task_id)
    counts = await store.item_counts(task_id)
    return [sum(counts.values()), int((task.input or {}).get("window", 4))]


@step
async def item_run(task_id: str, i: int) -> str:
    store = await _store(task_id)
    task = await store.get(task_id)
    await store.set_item(task_id, i, status="running")
    PROBE.item_started(task_id, i)
    try:
        given = task.input or {}
        delays = given.get("delays") or []
        await asyncio.sleep(float(delays[i] if i < len(delays) else given.get("delay", 0)))
    finally:
        PROBE.item_ended(task_id)
    await store.set_item(task_id, i, status="succeeded", result={"i": i})
    return "succeeded"


@workflow
async def probe_batch_item(task_id: str, i: int) -> str:
    return await item_run(task_id, i)


@workflow
async def probe_batch_task(task_id: str) -> str:
    count, window = await probe_batch_begin(task_id)
    await durable.run_children("agents.task.probe_batch_item", task_id, count, window)
    return await noop_end(task_id)


@step
async def fake_delivery(task_id: str, event: str) -> None:
    store = await _store(task_id)
    await store.add_delivery(task_id, event, f"{task_id}:{event}", 1, 200, None)
    PROBE.webhooks.append((task_id, event))


@workflow
async def fake_webhook(task_id: str, event: str) -> None:
    await fake_delivery(task_id, event)
