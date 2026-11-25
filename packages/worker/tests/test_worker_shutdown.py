"""A step cut off by a stopping worker (#254): run again on another worker when it
changes nothing outside (a read, a model call: charged once), and left for
reconciliation when it may have (a write: never sent again).

Two real workers on one task queue, on a local Temporal server of the test's own (a
stopped worker's activity would hold the shared time-skipping server). The ledger test
needs AGENT_BUILDER_DATABASE_URL."""

import asyncio
import uuid
from datetime import timedelta
from decimal import Decimal

import pytest
import pytest_asyncio
from temporalio.common import SearchAttributeKey
from temporalio.testing import WorkflowEnvironment
from test_billing import CARD, PricedModels, needs_db
from test_billing import ledger as ledger  # the fixture
from worker_support import spec_of

from agent_engine import FakeConnectors, FakeModels, RunContext, RunStatus
from agent_worker import TemporalEngine, build_worker
from agent_worker.journal import InMemoryOperationJournal

TRIAGE = {"message": "I was charged twice.", "customer_email": "ana@example.com"}


@pytest_asyncio.fixture
async def local():
    env = await WorkflowEnvironment.start_local(
        search_attributes=[SearchAttributeKey.for_keyword("AgentTenantId")]
    )
    try:
        yield env
    finally:
        await env.shutdown()


class Stuck:
    """An executor whose call never finishes: its worker stops while it's in flight."""

    def __init__(self):
        self.entered, self.calls = asyncio.Event(), []

    async def run(self, call):
        self.calls.append(call)
        self.entered.set()
        await asyncio.Event().wait()  # until the worker stops and cancels it


def cut_off_worker(client, queue, **executors):
    # A short grace: the step is still running when it ends, so the SDK fails it.
    return build_worker(client, task_queue=queue, max_cached_workflows=0,
                        graceful_shutdown=timedelta(seconds=0.5), **executors)  # fmt: skip


@needs_db
async def test_a_model_call_cut_off_runs_again_on_another_worker_and_is_charged_once(local, ledger):
    await ledger.grant(ledger.tenant, 10, reason="test credits")
    queue, spec = f"q-{uuid.uuid4().hex[:8]}", spec_of("support-triage")
    engine = TemporalEngine(local.client, spec, task_queue=queue,
                            context=RunContext(ledger.tenant, "alice"))  # fmt: skip
    engine.rate_card = CARD
    stuck, connectors = Stuck(), FakeConnectors({"file_ticket": {"ticket_id": "T-1"}})
    async with cut_off_worker(local.client, queue, models=stuck, connectors=connectors,
                              ledger=ledger):  # fmt: skip
        execution_id = await engine.admit(TRIAGE)
        await asyncio.wait_for(stuck.entered.wait(), 30)
    # Worker A is gone, mid-call. Worker B takes the run over.
    models = PricedModels()
    async with build_worker(local.client, task_queue=queue, max_cached_workflows=0,
                            models=models, connectors=connectors, ledger=ledger):  # fmt: skip
        run = await asyncio.wait_for(engine.settled(execution_id), 60)
    assert run.status is RunStatus.SUCCEEDED, run.error
    assert len(stuck.calls) == 1 and len(models.calls) == 1  # cut off once, then run again
    usage = [e for e in await ledger.entries(ledger.tenant, execution_id=execution_id)
             if e["kind"] == "usage" and e["node_id"] == "classify"]  # fmt: skip
    assert [e["credits"] for e in usage] == [Decimal("-0.12")]  # charged once
    balance = await ledger.balance(ledger.tenant)
    assert balance.held == 0  # held and pending: nothing left
    assert await ledger.pending(ledger.tenant, execution_id=execution_id) == []


@pytest.mark.parametrize("journaled", [True, False])
async def test_a_write_cut_off_needs_reconciliation_and_is_never_sent_again(local, journaled):
    """With the journal, and without it: the workflow itself never runs a write again."""
    queue, spec = f"q-{uuid.uuid4().hex[:8]}", spec_of("support-triage")
    engine = TemporalEngine(local.client, spec, task_queue=queue)
    journal = InMemoryOperationJournal() if journaled else None

    class Models:
        def run(self, call):
            from agent_engine import StepResult

            return StepResult({"category": "billing", "urgent": True})

    stuck = Stuck()
    async with cut_off_worker(local.client, queue, models=Models(), connectors=stuck,
                              journal=journal):  # fmt: skip
        execution_id = await engine.admit(TRIAGE)
        await asyncio.wait_for(stuck.entered.wait(), 30)
    connectors = FakeConnectors({"file_ticket": {"ticket_id": "T-2"}})
    async with build_worker(local.client, task_queue=queue, max_cached_workflows=0,
                            models=Models(), connectors=connectors, journal=journal):  # fmt: skip
        run = await asyncio.wait_for(engine.settled(execution_id), 60)
    assert run.status is RunStatus.NEEDS_RECONCILIATION, (run.status, run.error)
    assert connectors.calls_for("file_ticket") == []  # never sent again
    if journaled:
        [op] = journal.operations.values()
        assert op.status.value == "uncertain"  # recorded before the worker let it go


async def test_a_read_cut_off_runs_again_on_another_worker(local):
    queue, spec = f"q-{uuid.uuid4().hex[:8]}", spec_of("invoice-reminders")
    engine = TemporalEngine(local.client, spec, task_queue=queue)
    stuck = Stuck()
    async with cut_off_worker(local.client, queue, connectors=stuck):
        execution_id = await engine.admit({"customer_id": "c_1"})
        await asyncio.wait_for(stuck.entered.wait(), 30)
    invoices = {"invoices": [{"invoice_id": "inv_1", "amount_due": 10.0, "currency": "USD"}]}
    connectors = FakeConnectors({"list_overdue": invoices})
    drafts = FakeModels({"draft": {"subject": "Invoice inv_1", "body": "."}})
    async with build_worker(local.client, task_queue=queue, max_cached_workflows=0,
                            connectors=connectors, models=drafts):  # fmt: skip
        run = await asyncio.wait_for(engine.settled(execution_id), 60)
        assert run.status is RunStatus.WAITING, (run.status, run.error)  # went on
        await engine.cancel(execution_id)
    assert [c.node_id for c in stuck.calls] == ["list_overdue"]
    assert [c.node_id for c in connectors.calls] == ["list_overdue"]  # run again, once
