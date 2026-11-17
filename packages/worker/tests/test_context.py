"""The trusted execution envelope on Temporal (#76)."""

import os
import uuid

import pytest
from worker_support import example, running, spec_of

from agent_engine import ExecutionNotFound, FakeConnectors, FakeModels, RunContext, RunStatus
from agent_worker import TemporalEngine
from agent_worker.client import TENANT_ID
from agent_worker.journal import InMemoryOperationJournal, OperationStatus, PostgresOperationJournal

DATABASE_URL = os.environ.get("AGENT_BUILDER_DATABASE_URL")
INVOICES = {"invoices": [{"invoice_id": "inv_1", "amount_due": 1.0, "currency": "USD"}]}


def acme():
    return RunContext(str(uuid.uuid4()), "user_alice")


def executors(send=None):
    return {
        "connectors": FakeConnectors({"list_overdue": INVOICES, "send": send or {"id": "m_1"}}),
        "models": FakeModels({"draft": {"subject": "s", "body": "b"}}),
    }


async def approve(engine, run):
    p = run.pending[0]
    return await engine.approve(
        run.execution_id,
        p["instance"],
        token=p["token"],
        decision="approved",
        approver="u",
        role="finance_manager",
        payload_hash=p["payload_hash"],
    )


async def test_context_reaches_the_record_and_every_activity(env):
    ctx = acme()
    ex = executors()
    journal = InMemoryOperationJournal()
    async with running(
        env, spec_of("invoice-reminders"), context=ctx, journal=journal, **ex
    ) as engine:
        run = await approve(engine, await engine.start({"customer_id": "c_1"}))
    assert run.status is RunStatus.SUCCEEDED
    assert run.context == ctx.as_dict()
    calls = [*ex["connectors"].calls, *ex["models"].calls]
    assert {(c.tenant_id, c.principal_id) for c in calls} == {(ctx.tenant_id, "user_alice")}
    [op] = journal.operations.values()
    assert (op.tenant_id, op.principal_id) == (ctx.tenant_id, "user_alice")


async def test_a_tenant_id_in_the_input_has_no_effect(env):
    data = example("invoice-reminders")
    data["contract"]["input"]["properties"]["tenant_id"] = {"type": "string"}
    ctx, ex = acme(), executors()
    async with running(env, spec_of(data), context=ctx, **ex) as engine:
        run = await engine.start({"customer_id": "c_1", "tenant_id": str(uuid.uuid4())})
    assert run.tenant_id == ctx.tenant_id
    assert {c.tenant_id for c in ex["connectors"].calls} == {ctx.tenant_id}


async def test_the_search_attributes_carry_the_tenant_id_only(env):
    ctx = acme()
    async with running(env, spec_of("invoice-reminders"), context=ctx, **executors()) as engine:
        run = await engine.start({"customer_id": "c_1"})
        described = await env.client.get_workflow_handle(run.execution_id).describe()
    attributes = {pair.key.name: pair.value for pair in described.typed_search_attributes}
    custom = {k: v for k, v in attributes.items() if k == TENANT_ID.name or k.startswith("Agent")}
    assert custom == {TENANT_ID.name: ctx.tenant_id}
    assert "user_alice" not in str(attributes)  # the principal is not visible to Temporal


async def test_another_tenants_run_looks_missing(env):
    ctx = acme()
    spec = spec_of("invoice-reminders")
    async with running(env, spec, context=ctx, **executors()) as engine:
        run = await engine.start({"customer_id": "c_1"})
        pending = run.pending[0]
        for other in (acme(), None):  # another tenant, or no tenant at all
            intruder = TemporalEngine(env.client, spec, task_queue=engine.task_queue, context=other)
            with pytest.raises(ExecutionNotFound):
                await intruder.get(run.execution_id)
            with pytest.raises(ExecutionNotFound):
                await intruder.approve(
                    run.execution_id,
                    pending["instance"],
                    token=pending["token"],
                    decision="approved",
                    approver="mallory",
                    role="finance_manager",
                    payload_hash=pending["payload_hash"],
                )
            with pytest.raises(ExecutionNotFound):
                await intruder.cancel(run.execution_id)
        assert (await engine.get(run.execution_id)).status is RunStatus.WAITING


async def test_idempotency_keys_are_scoped_to_the_tenant(env):
    spec = spec_of("invoice-reminders")
    a, b = acme(), acme()
    one = TemporalEngine(env.client, spec, context=a)
    two = TemporalEngine(env.client, spec, context=b)
    assert one.execution_id_for("req-42") != two.execution_id_for("req-42")
    assert one.execution_id_for("req-42") == TemporalEngine(
        env.client, spec, context=a
    ).execution_id_for("req-42")


@pytest.mark.skipif(not DATABASE_URL, reason="set AGENT_BUILDER_DATABASE_URL")
async def test_a_run_is_journaled_inside_its_tenant_under_row_level_security(env):
    from platform_db import migrate

    schema = f"test_{uuid.uuid4().hex[:12]}"
    await migrate(DATABASE_URL, schema=schema)
    journal = await PostgresOperationJournal.connect(
        DATABASE_URL, schema=schema, role="agent_builder_app"
    )
    try:
        tenant, other = (
            await journal.db.create_tenant("Acme"),
            await journal.db.create_tenant("Globex"),
        )
        ctx = RunContext(tenant, "user_alice")
        async with running(
            env, spec_of("invoice-reminders"), context=ctx, journal=journal, **executors()
        ) as engine:
            run = await approve(engine, await engine.start({"customer_id": "c_1"}))
        assert run.status is RunStatus.SUCCEEDED
        async with journal.db.tenant(tenant) as conn:
            ids = [
                r["operation_id"]
                for r in await conn.fetch("SELECT operation_id FROM connector_operations")
            ]
        async with journal.db.tenant(other) as conn:
            assert await conn.fetchval("SELECT count(*) FROM connector_operations") == 0
        [op_id] = ids  # the send; the list is a read, not journaled
        op = await journal.get(op_id, tenant_id=tenant)
        assert op.status is OperationStatus.CONFIRMED
        assert (op.tenant_id, op.principal_id) == (tenant, "user_alice")
        assert await journal.get(op_id, tenant_id=other) is None  # RLS hides it
    finally:
        async with journal.pool.acquire() as conn:
            await conn.execute("RESET ROLE")
            await conn.execute(f'DROP SCHEMA "{schema}" CASCADE')
        await journal.close()


async def test_a_caller_without_an_action_cant_reach_the_connector(env):
    """Acceptance #24 on Temporal: the caller's grants travel in the trusted context."""
    ctx = RunContext(
        str(uuid.uuid4()), "user_alice", connector_actions=["billing.invoices.list_overdue"]
    )
    ex = executors()
    async with running(env, spec_of("invoice-reminders"), context=ctx, **ex) as engine:
        run = await approve(engine, await engine.start({"customer_id": "c_1"}))
    assert run.context["connector_actions"] == ["billing.invoices.list_overdue"]
    assert len(ex["connectors"].calls_for("list_overdue")) == 1
    assert ex["connectors"].calls_for("send") == []
    assert run.status is RunStatus.FAILED
    assert run.journal["send"]["error"]["code"] == "not_authorized"
