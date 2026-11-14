"""Record workflow histories for the replay tests (#58).

    uv run python packages/worker/tests/record_histories.py

Runs each scenario below on the time-skipping test server and saves its event
history to `histories/<scenario>.json`. `test_replay.py` replays every saved
history against the current workflow code, so a change that would break runs
already in flight fails CI.

Only re-record when a change is *meant* to be incompatible. In that case, guard
the old behaviour with `workflow.patched(...)` so in-flight runs keep working,
record the new histories, and keep the old ones. See the README.
"""

from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import Awaitable, Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

from temporalio.testing import WorkflowEnvironment

sys.path.insert(0, str(Path(__file__).parent))

from test_workflow import (  # noqa: E402
    TRIAGE_INPUT,
    approve,
    reminder_executors,
    triage_executors,
)
from worker_support import running, spec_of  # noqa: E402

from agent_engine import FakeConnectors, FakeModels, NodeError, RecordingEmitter  # noqa: E402

HISTORIES = Path(__file__).parent / "histories"

Scenario = Callable[[Any], Awaitable[str]]


async def triage_urgent(env) -> str:
    async with running(env, spec_of("support-triage"), **triage_executors()) as engine:
        return (await engine.start(TRIAGE_INPUT)).execution_id


async def triage_connector_fails(env) -> str:
    ex = triage_executors(file_ticket=NodeError("connector_error", "down"))
    async with running(env, spec_of("support-triage"), **ex) as engine:
        return (await engine.start(TRIAGE_INPUT)).execution_id


async def triage_retries(env) -> str:
    limited = NodeError("rate_limited")
    ex = triage_executors(classify=[limited, limited, {"category": "other", "urgent": False}])
    async with running(env, spec_of("support-triage"), **ex) as engine:
        return (await engine.start(TRIAGE_INPUT)).execution_id


async def account_brief(env) -> str:
    connectors = FakeConnectors(
        {"get_account": {"name": "Acme", "owner": "u_1"}, "list_invoices": {"invoices": []}}
    )
    models = FakeModels({"summarise": {"brief": "Acme is a new account."}})
    async with running(env, spec_of("account-brief"), models=models, connectors=connectors) as e:
        return (await e.start({"account_id": "a_1"})).execution_id


async def invoices_approved(env) -> str:
    async with running(env, spec_of("invoice-reminders"), **reminder_executors()) as engine:
        run = await approve(engine, await engine.start({"customer_id": "c_1"}))
        return run.execution_id


async def invoices_rejected(env) -> str:
    async with running(env, spec_of("invoice-reminders"), **reminder_executors()) as engine:
        waiting = await engine.start({"customer_id": "c_1"})
        return (await approve(engine, waiting, decision="rejected")).execution_id


async def invoices_approval_expires(env) -> str:
    async with running(env, spec_of("invoice-reminders"), **reminder_executors()) as engine:
        run = await engine.start({"customer_id": "c_1"})
        await env.sleep(timedelta(days=2, seconds=5))
        return (await engine.settled(run.execution_id)).execution_id


async def invoices_reconciled(env) -> str:
    ex = reminder_executors(send=RuntimeError("worker died mid-call"))
    async with running(env, spec_of("invoice-reminders"), **ex) as engine:
        run = await approve(engine, await engine.start({"customer_id": "c_1"}))
        run = await engine.reconcile(
            run.execution_id, "send", succeeded=True, output={"sent": True}
        )
        return run.execution_id


async def invoices_cancelled(env) -> str:
    async with running(env, spec_of("invoice-reminders"), **reminder_executors()) as engine:
        run = await engine.start({"customer_id": "c_1"})
        return (await engine.cancel(run.execution_id)).execution_id


async def order_signalled(env) -> str:
    async with running(env, spec_of("order-status-follow-up"), emitter=RecordingEmitter()) as e:
        run = await e.start({"order_id": "o_1", "priority": "express"})
        token = run.pending[0]["token"]
        run = await e.signal(
            run.execution_id,
            "wait_express",
            token=token,
            signal="order_shipped",
            payload={"carrier": "DHL"},
        )
        return run.execution_id


async def order_times_out(env) -> str:
    async with running(env, spec_of("order-status-follow-up"), emitter=RecordingEmitter()) as e:
        run = await e.start({"order_id": "o_2"})
        await env.sleep(timedelta(days=4, seconds=5))
        return (await e.settled(run.execution_id)).execution_id


SCENARIOS: dict[str, Scenario] = {
    f.__name__: f
    for f in (
        triage_urgent,
        triage_connector_fails,
        triage_retries,
        account_brief,
        invoices_approved,
        invoices_rejected,
        invoices_approval_expires,
        invoices_reconciled,
        invoices_cancelled,
        order_signalled,
        order_times_out,
    )
}


async def main() -> None:
    HISTORIES.mkdir(exist_ok=True)
    async with await WorkflowEnvironment.start_time_skipping() as env:
        for name, scenario in SCENARIOS.items():
            execution_id = await scenario(env)
            history = await env.client.get_workflow_handle(execution_id).fetch_history()
            # Pretty-printed with sorted keys, so re-recording gives readable diffs.
            data = json.loads(history.to_json())
            path = HISTORIES / f"{name}.json"
            path.write_text(json.dumps(data, indent=1, sort_keys=True) + "\n", encoding="utf-8")
            print(f"recorded {name}: {len(data['events'])} events -> {path.name}")


if __name__ == "__main__":
    asyncio.run(main())
