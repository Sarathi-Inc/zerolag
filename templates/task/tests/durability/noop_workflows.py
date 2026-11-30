"""Test-only workflows. The tests copy this file into a rendered package as
`app/_testing_workflows.py`; it never ships in a real agent.

`noop_task` reads `{"steps": n, "delay": seconds}` from the task's input and runs `n`
steps. Each step appends a `note` event (without a key, so a step that runs twice shows
twice) and then sleeps, which leaves time to kill the process mid-step. `"fail_at": i`
makes step i raise, so the workflow ends in ERROR.
"""

import asyncio

from .durable import current, step, step_attempt, workflow


@step
async def noop_begin(task_id: str) -> int:
    store = current().store
    task = await store.get(task_id)
    await store.set_status(task_id, "running")
    return int((task.input or {}).get("steps", 5))


@step
async def noop_step(task_id: str, i: int) -> int:
    store = current().store
    task = await store.get(task_id)
    await store.append_event(task_id, "note", {"step": i, "attempt": step_attempt()})
    if (task.input or {}).get("fail_at") == i:
        raise RuntimeError("a bug")
    await asyncio.sleep(float((task.input or {}).get("delay", 0)))
    return i


@step
async def noop_end(task_id: str) -> str:
    await current().store.set_status(task_id, "succeeded", result={"ok": True})
    return "succeeded"


@workflow
async def noop_task(task_id: str) -> str:
    n = await noop_begin(task_id)
    for i in range(n):
        await noop_step(task_id, i)
    return await noop_end(task_id)
