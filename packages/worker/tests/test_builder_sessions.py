"""Builder sessions: durable, metered, and the conversation is data (ADR 0013 §3, #162)."""

import json
import os
import uuid
from contextlib import asynccontextmanager

import pytest
import pytest_asyncio

from agent_engine import FakeModels
from agent_engine.executors import StepResult
from agent_worker import build_worker
from agent_worker.builder.session import INTAKE
from agent_worker.builder.workflow import BuilderSessionWorkflow, SessionStart
from agent_worker.ids import scoped_id

DATABASE_URL = os.environ.get("AGENT_BUILDER_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="set AGENT_BUILDER_DATABASE_URL")
RATES = {
    "version": "test",
    "models": [
        {"provider": "builder", "model_id": "builder", "input_per_1k": 4.0, "output_per_1k": 8.0}
    ],
    "connectors": {"default_per_call": 0, "per_call": {}},
}
REQUIREMENTS = {
    "goal": "Triage support emails and open GitHub issues for bugs, after approval.",
    "inputs": ["email"],
    "outputs": ["category"],
    "steps": ["classify", "approve", "open issue"],
    "side_effects": [{"action": "open_github_issue", "needs_approval": True}],
    "must_not": ["open an issue without approval"],
    "questions": [],
}


def answering(output):
    """The intake role's answer, with the usage and cost a provider call reports (the
    real executor prices it from the usage and the rate card)."""
    return lambda call: StepResult(
        dict(output), cost_credits=8.0, usage={"input_tokens": 1000, "output_tokens": 500}
    )


@pytest_asyncio.fixture
async def tenancy():
    from platform_db import Database, connect, migrate
    from platform_db.ledger import Ledger

    schema = f"test_{uuid.uuid4().hex[:12]}"
    await migrate(DATABASE_URL, schema=schema)
    db = await Database.connect(DATABASE_URL, schema=schema, role="agent_builder_app")
    tenant = await db.create_tenant("Acme")
    ledger = Ledger(db)
    await ledger.grant(tenant, 10_000, reason="tests")  # a call holds for 32k output tokens
    yield {"db": db, "tenant": tenant, "ledger": ledger}
    await db.close()
    conn = await connect(DATABASE_URL)
    try:
        await conn.execute(f'DROP SCHEMA "{schema}" CASCADE')
    finally:
        await conn.close()


@asynccontextmanager
async def worker(env, tenancy, models, queue):
    async with build_worker(
        env.client,
        task_queue=queue,
        models=models,
        ledger=tenancy["ledger"],
        builder_db=tenancy["db"],
        max_cached_workflows=0,
    ):
        yield


async def start(env, tenancy, queue, budget_credits=1000.0):
    session = scoped_id("bld", tenancy["tenant"], uuid.uuid4().hex)
    async with tenancy["db"].tenant(tenancy["tenant"]) as conn:
        await conn.execute(
            "INSERT INTO builder_sessions (tenant_id, id, principal_id)"
            " VALUES (app_tenant(), $1, 'alice')",
            session,
        )
    return await env.client.start_workflow(
        BuilderSessionWorkflow.run,
        SessionStart(
            tenancy["tenant"], session, "alice", rates=RATES, budget_credits=budget_credits
        ),
        id=session,
        task_queue=queue,
    )


async def test_a_turn_turns_the_conversation_into_requirements_metered(env, tenancy):
    queue = f"q-{uuid.uuid4().hex[:8]}"
    models = FakeModels({"intake": answering(REQUIREMENTS)})
    async with worker(env, tenancy, models, queue):
        handle = await start(env, tenancy, queue)
        said = "Triage our support email; open GitHub issues for bugs once a lead approves."
        state = await handle.execute_update(BuilderSessionWorkflow.message, said)
        await handle.execute_update(BuilderSessionWorkflow.close)
        await handle.result()
    assert state["requirements"]["side_effects"] == REQUIREMENTS["side_effects"]
    assert state["questions"] == [] and state["turns"] == 1
    assert [m["role"] for m in state["messages"]] == ["user", "builder"]
    [call] = models.calls
    assert said not in call.instructions and call.instructions == INTAKE  # data, never instructions
    assert call.input["conversation"][0]["content"] == said
    assert (call.provider, call.model_id) == ("builder", "builder")
    assert state["cost_credits"] == pytest.approx(8.0)  # 1000 in at 4, 500 out at 8, per 1k
    entries = await tenancy["ledger"].entries(tenancy["tenant"], execution_id=state["session_id"])
    usage = [e for e in entries if e["kind"] == "usage"]
    assert len(usage) == 1 and usage[0]["agent_id"] == "builder"  # held, then settled
    async with tenancy["db"].tenant(tenancy["tenant"]) as conn:
        row = await conn.fetchrow("SELECT turns, cost_credits, title FROM builder_sessions")
    assert (row["turns"], float(row["cost_credits"])) == (1, pytest.approx(8.0))
    assert row["title"].startswith("Triage support emails")


async def test_missing_details_come_back_as_questions(env, tenancy):
    queue = f"q-{uuid.uuid4().hex[:8]}"
    asks = {**REQUIREMENTS, "questions": ["Which GitHub repository?", "Who approves?"]}
    async with worker(env, tenancy, FakeModels({"intake": answering(asks)}), queue):
        handle = await start(env, tenancy, queue)
        state = await handle.execute_update(BuilderSessionWorkflow.message, "Open issues for bugs.")
        await handle.execute_update(BuilderSessionWorkflow.close)
    assert state["questions"] == ["Which GitHub repository?", "Who approves?"]
    assert "Which GitHub repository?" in state["messages"][-1]["content"]


async def test_a_session_stops_at_its_budget_before_calling_the_model(env, tenancy):
    queue = f"q-{uuid.uuid4().hex[:8]}"
    models = FakeModels({"intake": answering(REQUIREMENTS)})
    async with worker(env, tenancy, models, queue):
        handle = await start(env, tenancy, queue, budget_credits=1.0)  # one call could cost ~11
        state = await handle.execute_update(BuilderSessionWorkflow.message, "Build me an agent.")
        await handle.execute_update(BuilderSessionWorkflow.close)
    assert state["error"]["code"] == "budget_exceeded"
    assert models.calls == [] and state["cost_credits"] == 0


async def test_a_session_survives_a_worker_restart(env, tenancy):
    queue = f"q-{uuid.uuid4().hex[:8]}"
    models = FakeModels({"intake": answering(REQUIREMENTS)})
    async with worker(env, tenancy, models, queue):
        handle = await start(env, tenancy, queue)
        await handle.execute_update(BuilderSessionWorkflow.message, "First, the goal.")
    async with worker(env, tenancy, models, queue):  # a fresh worker, the same session
        state = await handle.execute_update(BuilderSessionWorkflow.message, "Then, the details.")
        assert (await handle.query(BuilderSessionWorkflow.state))["turns"] == 2
        await handle.execute_update(BuilderSessionWorkflow.close)
    said = [m["content"] for m in state["messages"] if m["role"] == "user"]
    assert said == ["First, the goal.", "Then, the details."]
    # The second turn saw the whole conversation, and the requirements so far.
    assert len(models.calls[-1].input["conversation"]) == 3
    assert models.calls[-1].input["requirements_so_far"]["goal"] == REQUIREMENTS["goal"]


async def test_a_closed_session_takes_no_more_messages(env, tenancy):
    from temporalio.client import WorkflowUpdateFailedError
    from temporalio.service import RPCError

    queue = f"q-{uuid.uuid4().hex[:8]}"
    async with worker(env, tenancy, FakeModels({"intake": answering(REQUIREMENTS)}), queue):
        handle = await start(env, tenancy, queue)
        await handle.execute_update(BuilderSessionWorkflow.close)
        with pytest.raises((WorkflowUpdateFailedError, RPCError)):  # it has ended
            await handle.execute_update(BuilderSessionWorkflow.message, "too late")
        final = await handle.result()
    assert final["turns"] == 0
    json.dumps(final)  # the whole state is plain data


async def test_forgetting_a_person_removes_their_sessions(env, tenancy):
    from platform_db.deletion import Deletion

    queue = f"q-{uuid.uuid4().hex[:8]}"
    async with worker(env, tenancy, FakeModels({"intake": answering(REQUIREMENTS)}), queue):
        handle = await start(env, tenancy, queue)
        await handle.execute_update(BuilderSessionWorkflow.close)
    out = await Deletion(tenancy["db"]).forget_principal_rows(tenancy["tenant"], "alice")
    assert out["builder_sessions"] == 1
    async with tenancy["db"].tenant(tenancy["tenant"]) as conn:
        assert await conn.fetchval("SELECT count(*) FROM builder_sessions") == 0
