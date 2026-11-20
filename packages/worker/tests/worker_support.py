"""Helpers shared by the worker tests."""

import asyncio
import contextlib
import itertools
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import yaml
from temporalio.client import WorkflowExecutionStatus
from temporalio.service import RPCError

from agent_spec import AgentSpec, parse_spec
from agent_worker import TemporalEngine, build_worker

EXAMPLES = Path(__file__).resolve().parents[3] / "examples"


def example(name: str) -> dict[str, Any]:
    return yaml.safe_load((EXAMPLES / f"{name}.yaml").read_text())


def spec_of(name_or_data: str | dict[str, Any]) -> AgentSpec:
    return parse_spec(example(name_or_data) if isinstance(name_or_data, str) else name_or_data)


def find(data: dict[str, Any], node_id: str) -> dict[str, Any]:
    def search(nodes):
        for n in nodes:
            if n["id"] == node_id:
                return n
            for b in n.get("branches", []):
                if (r := search(b["nodes"])) is not None:
                    return r
            if "body" in n and (r := search(n["body"]["nodes"])) is not None:
                return r
        return None

    found = search(data["workflow"]["nodes"])
    assert found is not None, node_id
    return found


@asynccontextmanager
async def running(env, spec: AgentSpec, *, context: Any = None, **executors: Any):
    """A worker on its own task queue, and an engine that talks to it.

    Before the worker stops, runs that have ended are let finish their final
    activities (the runs index, the sandbox): an activity left with no worker holds
    the test server's time skipping for every later test. Runs still open after that
    are terminated, so their timers can't hold it up either.
    """
    queue = f"q-{uuid.uuid4().hex[:8]}"
    ids = itertools.count(1)
    started: list[str] = []

    def new_id() -> str:
        started.append(f"exec_{queue}_{next(ids)}")
        return started[-1]

    try:
        async with build_worker(env.client, task_queue=queue, max_cached_workflows=0, **executors):
            yield TemporalEngine(env.client, spec, task_queue=queue, new_id=new_id, context=context)
            await finish_ended(env, started)
    finally:
        await terminate_open(env, started)


async def finish_ended(env, execution_ids: list[str], timeout: float = 30.0) -> None:
    """Wait for runs whose record has ended to close: their final activities run while
    the worker is still here."""
    from agent_worker.workflow import AgentRunWorkflow

    for execution_id in execution_ids:
        handle = env.client.get_workflow_handle(execution_id)
        try:
            if (await handle.describe()).status != WorkflowExecutionStatus.RUNNING:
                continue
            record = await handle.query(AgentRunWorkflow.get_record)
        except RPCError:
            continue  # never started
        if record and record.get("status") in ("succeeded", "failed", "cancelled"):
            with contextlib.suppress(Exception):
                await asyncio.wait_for(handle.result(), timeout)


async def terminate_open(env, execution_ids: list[str]) -> None:
    for execution_id in execution_ids:
        handle = env.client.get_workflow_handle(execution_id)
        try:
            if (await handle.describe()).status == WorkflowExecutionStatus.RUNNING:
                await handle.terminate("test finished")
        except RPCError:
            pass  # never started
