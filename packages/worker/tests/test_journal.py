"""The connector operation journal (#56, §10, acceptance #15).

The journal contract runs against the in-memory journal and, when
AGENT_BUILDER_DATABASE_URL is set (CI sets it), against PostgreSQL.
"""

import os
import uuid

import pytest
import pytest_asyncio
from temporalio.exceptions import ApplicationError
from temporalio.testing import ActivityEnvironment
from worker_support import running, spec_of

from agent_engine import ConnectorCall, FakeConnectors, FakeModels, NodeError, RunStatus
from agent_engine.operations import idempotency_key, operation_id, request_hash
from agent_worker.activities import UNCERTAIN, AgentActivities, SettleRequest
from agent_worker.journal import (
    InMemoryOperationJournal,
    InvalidTransition,
    Operation,
    OperationStatus,
    PostgresOperationJournal,
)
from platform_db import connect, migrate

S = OperationStatus
DATABASE_URL = os.environ.get("AGENT_BUILDER_DATABASE_URL")


class Scoped:
    """A journal used as one tenant: the tests below exercise the contract, not scoping."""

    def __init__(self, inner, tenant):
        self.inner, self.tenant = inner, tenant

    async def begin(self, op):
        return await self.inner.begin(op)

    async def transition(self, operation_id, expected, new, **fields):
        return await self.inner.transition(
            operation_id, expected, new, tenant_id=self.tenant, **fields
        )

    async def get(self, operation_id):
        return await self.inner.get(operation_id, tenant_id=self.tenant)


@pytest_asyncio.fixture(params=["memory", "postgres"])
async def journal(request):
    if request.param == "memory":
        yield Scoped(InMemoryOperationJournal(), str(uuid.uuid4()))
        return
    if not DATABASE_URL:
        pytest.skip("set AGENT_BUILDER_DATABASE_URL to test the PostgreSQL journal")
    schema = f"test_{uuid.uuid4().hex[:12]}"  # dropped afterwards: no rows left behind
    await migrate(DATABASE_URL, schema=schema)
    # As the application role, so row-level security applies (ADR 0007).
    store = await PostgresOperationJournal.connect(
        DATABASE_URL, schema=schema, role="agent_builder_app"
    )
    try:
        yield Scoped(store, await store.db.create_tenant("acme"))
    finally:
        async with store.pool.acquire() as conn:
            await conn.execute("RESET ROLE")
            await conn.execute(f'DROP SCHEMA "{schema}" CASCADE')
        await store.close()


def new_op(journal, **overrides):
    execution = f"exec_{uuid.uuid4().hex[:8]}"
    req = request_hash("gmail", "messages.send", {"to": "a@example.com"})
    fields = {
        "operation_id": operation_id(execution, "send", req),
        "execution_id": execution,
        "instance": "send",
        "node_id": "send",
        "connector": "gmail",
        "action": "messages.send",
        "idempotency_key": idempotency_key(execution, "send", req),
        "request_hash": req,
        "tenant_id": journal.tenant,
    }
    return Operation(**(fields | overrides))


async def test_postgres_journal_needs_a_migrated_database():
    if not DATABASE_URL:
        pytest.skip("set AGENT_BUILDER_DATABASE_URL to test the PostgreSQL journal")
    schema = f"test_{uuid.uuid4().hex[:12]}"
    conn = await connect(DATABASE_URL, schema=schema)  # an empty schema
    try:
        with pytest.raises(RuntimeError, match="platform-db migrate"):
            await PostgresOperationJournal.connect(DATABASE_URL, schema=schema)
    finally:
        await conn.execute(f'DROP SCHEMA "{schema}" CASCADE')
        await conn.close()


# --- the journal contract -------------------------------------------------------------


async def test_begin_records_prepared_once(journal):
    op = new_op(journal)
    first = await journal.begin(op)
    second = await journal.begin(op)
    assert first.status is S.PREPARED
    assert second.operation_id == op.operation_id
    assert (await journal.get(op.operation_id)).status is S.PREPARED


async def test_happy_path(journal):
    op = await journal.begin(new_op(journal))
    await journal.transition(op.operation_id, S.PREPARED, S.SUBMITTED, attempts=1)
    done = await journal.transition(
        op.operation_id, S.SUBMITTED, S.CONFIRMED, response={"id": "m_1"}, provider_reference="m_1"
    )
    assert done.status is S.CONFIRMED
    assert done.response == {"id": "m_1"}
    assert done.attempts == 1
    stored = await journal.get(op.operation_id)
    assert stored.provider_reference == "m_1"


async def test_uncertain_must_be_reconciled(journal):
    op = await journal.begin(new_op(journal))
    await journal.transition(op.operation_id, S.PREPARED, S.SUBMITTED)
    await journal.transition(op.operation_id, S.SUBMITTED, S.UNCERTAIN)
    with pytest.raises(InvalidTransition):
        await journal.transition(op.operation_id, S.UNCERTAIN, S.CONFIRMED)  # no shortcut
    await journal.transition(op.operation_id, S.UNCERTAIN, S.RECONCILING)
    settled = await journal.transition(
        op.operation_id, S.RECONCILING, S.FAILED, error={"code": "x"}
    )
    assert settled.status is S.FAILED


async def test_transitions_are_compare_and_set(journal):
    op = await journal.begin(new_op(journal))
    await journal.transition(op.operation_id, S.PREPARED, S.SUBMITTED)
    with pytest.raises(InvalidTransition, match="not prepared"):
        await journal.transition(
            op.operation_id, S.PREPARED, S.SUBMITTED
        )  # someone got there first


@pytest.mark.parametrize(
    ("start", "new"),
    [(S.PREPARED, S.CONFIRMED), (S.CONFIRMED, S.SUBMITTED), (S.FAILED, S.RECONCILING)],
)
async def test_illegal_transitions(journal, start, new):
    op = await journal.begin(new_op(journal))
    with pytest.raises(InvalidTransition):
        await journal.transition(op.operation_id, start, new)


# --- the connector activity -----------------------------------------------------------------


def send_call(execution="exec_a", body="hello", tenant=None):
    data = {"to": "a@example.com", "body": body}
    req = request_hash("gmail", "messages.send", data)
    return ConnectorCall(
        execution_id=execution,
        node_id="send",
        instance="send",
        connector="gmail",
        action="messages.send",
        input=data,
        idempotency_key=idempotency_key(execution, "send", req),
        side_effects=True,
        attempt=1,
        tenant_id=tenant,
    )


def op_of(call):
    return operation_id(
        call.execution_id, call.instance, request_hash(call.connector, call.action, call.input)
    )


async def test_confirmed_operation_is_never_resent(journal):
    fake = FakeConnectors({"send": {"id": "m_1"}})
    acts = AgentActivities(connectors=fake, journal=journal.inner)
    call = send_call(f"exec_{uuid.uuid4().hex[:6]}", tenant=journal.tenant)
    first = await ActivityEnvironment().run(acts.run_connector, call)
    again = await ActivityEnvironment().run(acts.run_connector, call)  # e.g. a retried activity
    assert first.output == again.output == {"id": "m_1"}
    assert len(fake.calls) == 1
    stored = await journal.get(op_of(call))
    assert stored.status is S.CONFIRMED and stored.provider_reference == "m_1"


async def test_definitive_failure_is_recorded_and_not_resent(journal):
    fake = FakeConnectors({"send": NodeError("not_authorized", "token revoked")})
    acts = AgentActivities(connectors=fake, journal=journal.inner)
    call = send_call(f"exec_{uuid.uuid4().hex[:6]}", tenant=journal.tenant)
    for _ in range(2):
        with pytest.raises(ApplicationError) as err:
            await ActivityEnvironment().run(acts.run_connector, call)
        assert err.value.type == "NodeError"
    assert len(fake.calls) == 1
    assert (await journal.get(op_of(call))).error["code"] == "not_authorized"


async def test_crash_during_the_call_is_uncertain(journal):
    fake = FakeConnectors({"send": RuntimeError("connection reset")})
    acts = AgentActivities(connectors=fake, journal=journal.inner)
    call = send_call(f"exec_{uuid.uuid4().hex[:6]}", tenant=journal.tenant)
    with pytest.raises(ApplicationError) as err:
        await ActivityEnvironment().run(acts.run_connector, call)
    assert err.value.type == UNCERTAIN
    assert (await journal.get(op_of(call))).status is S.UNCERTAIN


async def test_unfinished_earlier_attempt_is_uncertain_and_not_resent(journal):
    """A worker died after dispatching: the journal says submitted, with no outcome."""
    fake = FakeConnectors({"send": {"id": "m_1"}})
    acts = AgentActivities(connectors=fake, journal=journal.inner)
    call = send_call(f"exec_{uuid.uuid4().hex[:6]}", tenant=journal.tenant)
    op = await journal.begin(
        Operation(
            operation_id=op_of(call),
            execution_id=call.execution_id,
            instance=call.instance,
            node_id=call.node_id,
            connector=call.connector,
            action=call.action,
            idempotency_key=call.idempotency_key,
            request_hash=request_hash(call.connector, call.action, call.input),
            tenant_id=journal.tenant,
        )
    )
    await journal.transition(op.operation_id, S.PREPARED, S.SUBMITTED)
    with pytest.raises(ApplicationError) as err:
        await ActivityEnvironment().run(acts.run_connector, call)
    assert err.value.type == UNCERTAIN
    assert fake.calls == []  # never sent again
    assert (await journal.get(op.operation_id)).status is S.UNCERTAIN


async def test_changed_request_is_a_new_operation(journal):
    fake = FakeConnectors({"send": {"id": "m_1"}})
    acts = AgentActivities(connectors=fake, journal=journal.inner)
    execution = f"exec_{uuid.uuid4().hex[:6]}"
    one, two = (
        send_call(execution, "hello", journal.tenant),
        send_call(execution, "hello, edited", journal.tenant),
    )
    await ActivityEnvironment().run(acts.run_connector, one)
    await ActivityEnvironment().run(acts.run_connector, two)
    assert op_of(one) != op_of(two)
    assert one.idempotency_key != two.idempotency_key
    assert len(fake.calls) == 2


async def test_settle_records_an_operators_decision(journal):
    acts = AgentActivities(
        connectors=FakeConnectors({"send": RuntimeError("reset")}), journal=journal.inner
    )
    call = send_call(f"exec_{uuid.uuid4().hex[:6]}", tenant=journal.tenant)
    with pytest.raises(ApplicationError):
        await ActivityEnvironment().run(acts.run_connector, call)
    await ActivityEnvironment().run(
        acts.settle_operation,
        SettleRequest(op_of(call), succeeded=True, output={"id": "m_9"}, tenant_id=journal.tenant),
    )
    settled = await journal.get(op_of(call))
    assert settled.status is S.CONFIRMED and settled.response == {"id": "m_9"}
    # settling twice (a retried activity) is harmless
    await ActivityEnvironment().run(
        acts.settle_operation,
        SettleRequest(op_of(call), succeeded=True, output={"id": "m_9"}, tenant_id=journal.tenant),
    )


async def test_read_only_calls_are_not_journaled(journal):
    acts = AgentActivities(connectors=FakeConnectors({"send": {"ok": True}}), journal=journal.inner)
    call = send_call(f"exec_{uuid.uuid4().hex[:6]}", tenant=journal.tenant)
    read = ConnectorCall(**{**call.__dict__, "side_effects": False})
    await ActivityEnvironment().run(acts.run_connector, read)
    assert await journal.get(op_of(call)) is None


# --- end to end on Temporal ---------------------------------------------------------------


INVOICES = {"invoices": [{"invoice_id": "inv_1", "amount_due": 1.0, "currency": "USD"}]}


async def approve(engine, run):
    p = run.pending[0]
    return await engine.approve(
        run.execution_id,
        "approve",
        token=p["token"],
        decision="approved",
        approver="u",
        role="finance_manager",
        payload_hash=p["payload_hash"],
    )


async def test_workflow_journals_and_settles(env):
    journal = InMemoryOperationJournal()
    connectors = FakeConnectors({"list_overdue": INVOICES, "send": RuntimeError("worker died")})
    models = FakeModels({"draft": {"subject": "s", "body": "b"}})
    async with running(
        env, spec_of("invoice-reminders"), models=models, connectors=connectors, journal=journal
    ) as engine:
        run = await approve(engine, await engine.start({"customer_id": "c_1"}))
        assert run.status is RunStatus.NEEDS_RECONCILIATION
        op = run.journal["send"]["operation_id"]
        assert (await journal.get(op)).status is S.UNCERTAIN
        run = await engine.reconcile(run.execution_id, "send", succeeded=True, output={"id": "m_7"})
    assert run.output == {"status": "sent"}
    assert len(connectors.calls_for("send")) == 1  # never blindly resent
    settled = await journal.get(op)
    assert settled.status is S.CONFIRMED
    assert settled.response == {"id": "m_7"}
    assert list(journal.operations) == [(None, op)]  # list_overdue is a read: not journaled
