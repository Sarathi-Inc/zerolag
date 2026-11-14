"""The interpreter on a runtime that waits in place, the way the Temporal runtime will.

The in-memory runtime suspends a run and replays it later. A Temporal workflow
instead keeps running and *waits* for a signal or a timer. These tests drive the
same interpreter on such a runtime, so #54 only has to map these calls onto
Temporal's APIs.
"""

import asyncio

from conftest import example, find, spec_of
from jsonschema import Draft202012Validator
from test_engine import INVOICES

from agent_engine import (
    ExecutionRecord,
    FakeClock,
    FakeConnectors,
    FakeModels,
    Interpreter,
    NodeError,
)
from agent_engine.signals import apply_approval
from agent_engine.state import RunStatus


class WaitingRuntime:
    """Waits for journal changes instead of suspending. Stands in for Temporal."""

    def __init__(self, models, connectors, clock):
        self.models, self.connectors, self.clock = models, connectors, clock
        self.changed = asyncio.Event()
        self.checkpoints = 0

    def now(self):
        return self.clock.now()

    def new_token(self):
        return "tok"

    def checkpoint(self, record):
        self.checkpoints += 1  # Temporal keeps its own durable history

    async def execute(self, call):
        executor = self.models if call.__class__.__name__ == "ModelCall" else self.connectors
        return executor.run(call)

    async def sleep(self, seconds):
        self.clock.advance(seconds)

    async def wait_for(self, record, instance, deadline_at):
        record.status = RunStatus.WAITING
        while record.journal[instance]["status"] == "waiting":
            if self.clock.now() >= deadline_at:
                return False
            await self.changed.wait()
            self.changed.clear()
        record.status = RunStatus.RUNNING
        return True


def setup(data=None):
    spec = spec_of(data or "invoice-reminders")
    clock = FakeClock()
    models = FakeModels(
        {"draft": lambda c: {"subject": c.input["invoice"]["invoice_id"], "body": "..."}}
    )
    connectors = FakeConnectors({"list_overdue": INVOICES, "send": {"sent": True}})
    runtime = WaitingRuntime(models, connectors, clock)
    record = ExecutionRecord(
        execution_id="exec_t",
        agent_id=spec.id,
        agent_version=spec.version,
        idempotency_key=None,
        input={"customer_id": "c_1"},
        started_at=clock.now(),
        deadline_at=clock.now() + spec.limits.max_duration_seconds,
    )
    interp = Interpreter(spec, record, runtime, Draft202012Validator(spec.contract.output))
    return spec, clock, models, connectors, runtime, record, interp


async def until_waiting(record, instance):
    while record.journal.get(instance, {}).get("status") != "waiting":
        await asyncio.sleep(0)


def test_approval_resolves_in_place():
    _, clock, models, connectors, runtime, record, interp = setup()

    async def scenario():
        task = asyncio.create_task(interp.run())
        await until_waiting(record, "approve")
        entry = record.journal["approve"]
        apply_approval(
            record,
            "approve",
            clock.now(),
            token="tok",
            decision="approved",
            approver="u_1",
            role="finance_manager",
            payload_hash=entry["payload_hash"],
        )
        runtime.changed.set()
        await task

    asyncio.run(scenario())
    assert record.status is RunStatus.SUCCEEDED
    assert record.output == {"status": "sent"}
    assert len(models.calls) == 2  # drafted once, never replayed
    assert len(connectors.calls_for("send")) == 1


def test_rejection_resolves_in_place():
    _, clock, _, connectors, runtime, record, interp = setup()

    async def scenario():
        task = asyncio.create_task(interp.run())
        await until_waiting(record, "approve")
        apply_approval(
            record,
            "approve",
            clock.now(),
            token="tok",
            decision="rejected",
            approver="u_1",
            role="finance_manager",
            payload_hash=record.journal["approve"]["payload_hash"],
        )
        runtime.changed.set()
        await task

    asyncio.run(scenario())
    assert record.output == {"status": "rejected"}
    assert connectors.calls_for("send") == []


def test_deadline_passes_while_waiting():
    _, clock, _, connectors, runtime, record, interp = setup()

    async def scenario():
        task = asyncio.create_task(interp.run())
        await until_waiting(record, "approve")
        clock.advance(172_801)  # past the approval's expiry
        runtime.changed.set()  # a durable timer firing, in Temporal terms
        await task

    asyncio.run(scenario())
    assert record.status is RunStatus.FAILED
    assert record.error["node"] == "approve"
    assert record.error["reason"] == "timeout"
    assert connectors.calls_for("send") == []


def test_retries_use_the_runtime_sleep():
    data = example("invoice-reminders")
    find(data, "list_overdue")["retry_policy"] = "default"
    data["retry_policies"] = {
        "default": {
            "max_attempts": 2,
            "initial_backoff_ms": 1000,
            "max_backoff_ms": 1000,
            "jitter": False,
            "retryable_errors": ["rate_limited"],
        }
    }
    _, clock, _, connectors, _, record, interp = setup(data)
    connectors.responses["list_overdue"] = [NodeError("rate_limited"), {"invoices": []}]
    start = clock.now()
    asyncio.run(interp.run())
    assert record.output == {"status": "nothing_due"}
    assert clock.now() - start == 1.0  # one backoff, through runtime.sleep
