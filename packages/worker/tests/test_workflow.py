"""Agent runs on Temporal (#54), on the SDK's time-skipping test server."""

import uuid
from datetime import timedelta

import pytest
from temporalio.client import WorkflowExecutionStatus
from worker_support import EXAMPLES, example, find, running, spec_of, terminate_open

from agent_engine import (
    Engine,
    FakeClock,
    FakeConnectors,
    FakeModels,
    NodeError,
    RecordingEmitter,
    RunStatus,
    SignalRejected,
)
from agent_engine.errors import InputNotValid, SpecNotValid
from agent_spec import load_spec
from agent_worker import TemporalEngine, build_worker

TRIAGE_INPUT = {"message": "I was charged twice", "customer_email": "a@example.com"}
INVOICES = {
    "invoices": [
        {"invoice_id": "inv_1", "amount_due": 10.0, "currency": "USD"},
        {"invoice_id": "inv_2", "amount_due": 20.0, "currency": "USD"},
    ]
}


def triage_executors(**overrides):
    return {
        "models": FakeModels(
            {"classify": overrides.get("classify", {"category": "billing", "urgent": True})}
        ),
        "connectors": FakeConnectors(
            {"file_ticket": overrides.get("file_ticket", {"ticket_id": "T-1"})}
        ),
    }


def reminder_executors(send=None):
    return {
        "models": FakeModels(
            {
                "draft": lambda c: {
                    "subject": f"Invoice {c.input['invoice']['invoice_id']}",
                    "body": ".",
                }
            }
        ),
        "connectors": FakeConnectors({"list_overdue": INVOICES, "send": send or {"sent": True}}),
    }


async def approve(engine, run, **overrides):
    pending = run.pending[0]
    args = {
        "token": pending["token"],
        "decision": "approved",
        "approver": "u_1",
        "role": "finance_manager",
        "payload_hash": pending["payload_hash"],
    }
    args.update(overrides)
    return await engine.approve(run.execution_id, pending["instance"], **args)


# --- end to end -----------------------------------------------------------------------


async def test_support_triage(env):
    ex = triage_executors()
    async with running(env, spec_of("support-triage"), **ex) as engine:
        run = await engine.start(TRIAGE_INPUT)
    assert run.status is RunStatus.SUCCEEDED
    assert run.output == {"category": "billing", "ticket_filed": True}
    assert ex["connectors"].calls[0].idempotency_key.startswith(f"{run.execution_id}:file_ticket:")


async def test_failure_path_reads_the_error(env):
    ex = triage_executors(file_ticket=NodeError("connector_error", "helpdesk is down"))
    async with running(env, spec_of("support-triage"), **ex) as engine:
        run = await engine.start(TRIAGE_INPUT)
    assert run.output == {
        "category": "billing",
        "ticket_filed": False,
        "error_code": "connector_error",
    }


async def test_parallel_account_brief(env):
    connectors = FakeConnectors(
        {"get_account": {"name": "Acme", "owner": "u_1"}, "list_invoices": {"invoices": []}}
    )
    models = FakeModels({"summarise": {"brief": "Acme is a new account."}})
    async with running(
        env, spec_of("account-brief"), models=models, connectors=connectors
    ) as engine:
        run = await engine.start({"account_id": "a_1"})
    assert run.output == {"account_id": "a_1", "brief": "Acme is a new account."}


async def test_invoice_approval(env):
    ex = reminder_executors()
    async with running(env, spec_of("invoice-reminders"), **ex) as engine:
        run = await engine.start({"customer_id": "c_1"})
        assert run.status is RunStatus.WAITING
        drafted = {c.instance for c in ex["models"].calls}  # concurrent, so in any order
        assert drafted == {"drafts[inv_1]/draft", "drafts[inv_2]/draft"}
        run = await approve(engine, run)
    assert run.output == {"status": "sent"}
    [send] = ex["connectors"].calls_for("send")
    assert [m["subject"] for m in send.input["messages"]] == ["Invoice inv_1", "Invoice inv_2"]


async def test_order_wait_and_signal(env):
    emitter = RecordingEmitter()
    async with running(env, spec_of("order-status-follow-up"), emitter=emitter) as engine:
        run = await engine.start({"order_id": "o_1", "priority": "express"})
        [pending] = run.pending
        run = await engine.signal(
            run.execution_id,
            "wait_express",
            token=pending["token"],
            signal="order_shipped",
            payload={"carrier": "DHL"},
        )
    assert run.output == {"order_id": "o_1", "outcome": "shipped"}
    assert emitter.calls[0].payload == {"order_id": "o_1", "event": "order.shipped"}


async def test_same_outcome_as_the_in_memory_engine(env):
    """Parity: the same spec and fakes give the same output and node outcomes."""
    memory = Engine(spec_of("invoice-reminders"), clock=FakeClock(), **reminder_executors())
    m_run = memory.start({"customer_id": "c_1"})
    m_pending = m_run.pending[0]
    m_run = memory.approve(
        m_run.execution_id,
        "approve",
        token=m_pending["token"],
        decision="approved",
        approver="u_1",
        role="finance_manager",
        payload_hash=m_pending["payload_hash"],
    )
    async with running(env, spec_of("invoice-reminders"), **reminder_executors()) as engine:
        t_run = await approve(engine, await engine.start({"customer_id": "c_1"}))
    assert t_run.output == m_run.output
    assert {k: v["status"] for k, v in t_run.journal.items()} == {
        k: v["status"] for k, v in m_run.journal.items()
    }
    assert (
        t_run.journal["approve"]["approved_payload_hash"]
        == m_run.journal["approve"]["approved_payload_hash"]
    )


# --- validation --------------------------------------------------------------------------


async def test_input_and_spec_are_validated(env):
    with pytest.raises(SpecNotValid):
        TemporalEngine(env.client, load_spec(EXAMPLES / "invalid" / "cycle.yaml"))
    async with running(env, spec_of("support-triage"), **triage_executors()) as engine:
        with pytest.raises(InputNotValid):
            await engine.start({"message": "hi"})


@pytest.mark.parametrize(
    "overrides",
    [
        {"token": "guessed"},
        {"role": "intern"},
        {"payload_hash": "sha256:" + "0" * 64},
        {"decision": "maybe"},
    ],
)
async def test_bad_approvals_are_rejected_and_change_nothing(env, overrides):
    async with running(env, spec_of("invoice-reminders"), **reminder_executors()) as engine:
        run = await engine.start({"customer_id": "c_1"})
        with pytest.raises(SignalRejected):
            await approve(engine, run, **overrides)
        assert (await engine.get(run.execution_id)).status is RunStatus.WAITING


async def test_duplicate_approval_is_rejected(env):
    ex = reminder_executors()
    async with running(env, spec_of("invoice-reminders"), **ex) as engine:
        waiting = await engine.start({"customer_id": "c_1"})
        await approve(engine, waiting)
        with pytest.raises(SignalRejected):
            await approve(engine, waiting)
    assert len(ex["connectors"].calls_for("send")) == 1


# --- time ----------------------------------------------------------------------------------


async def test_approval_expires_on_a_durable_timer(env):
    async with running(env, spec_of("invoice-reminders"), **reminder_executors()) as engine:
        run = await engine.start({"customer_id": "c_1"})
        await env.sleep(timedelta(days=2, seconds=5))  # time-skipping: instant
        run = await engine.settled(run.execution_id)
    assert run.status is RunStatus.FAILED
    assert run.error["node"] == "approve"
    assert run.error["reason"] == "timeout"


async def test_wait_timeout_escalates(env):
    async with running(
        env, spec_of("order-status-follow-up"), emitter=RecordingEmitter()
    ) as engine:
        run = await engine.start({"order_id": "o_1", "priority": "express"})
        await env.sleep(timedelta(days=1, seconds=5))
        run = await engine.settled(run.execution_id)
    assert run.output == {"order_id": "o_1", "outcome": "escalated"}


async def test_retries_back_off_on_durable_timers(env):
    rate_limited = NodeError("rate_limited")
    ex = triage_executors(
        classify=[rate_limited, rate_limited, {"category": "other", "urgent": False}]
    )
    async with running(env, spec_of("support-triage"), **ex) as engine:
        run = await engine.start(TRIAGE_INPUT)
    assert run.status is RunStatus.SUCCEEDED
    assert run.journal["classify"]["attempts"] == 3
    assert [t["event"] for t in run.trace if t["instance"] == "classify"].count("retrying") == 2


async def test_non_retryable_error_fails_once(env):
    ex = triage_executors(classify=NodeError("not_authorized"))
    async with running(env, spec_of("support-triage"), **ex) as engine:
        run = await engine.start(TRIAGE_INPUT)
    assert run.error["reason"] == "non_retryable"
    assert len(ex["models"].calls) == 1


# --- durability ------------------------------------------------------------------------------


async def test_idempotent_admission(env):
    ex = triage_executors()
    async with running(env, spec_of("support-triage"), **ex) as engine:
        first = await engine.start(TRIAGE_INPUT, idempotency_key="req-1")
        second = await engine.start(TRIAGE_INPUT, idempotency_key="req-1")  # after completion
    assert first.execution_id == second.execution_id
    assert len(ex["connectors"].calls) == 1


async def test_run_survives_a_worker_restart(env):
    """Acceptance #13 and #17: a new worker continues the run; completed work isn't redone."""
    ex = reminder_executors()
    spec = spec_of("invoice-reminders")
    queue = f"q-{uuid.uuid4().hex[:8]}"
    engine = TemporalEngine(env.client, spec, task_queue=queue)
    async with build_worker(env.client, task_queue=queue, max_cached_workflows=0, **ex):
        run = await engine.start({"customer_id": "c_1"})
    leftovers = [run.execution_id]
    assert run.status is RunStatus.WAITING  # the first worker is gone now
    async with build_worker(
        env.client, task_queue=queue, max_cached_workflows=0, **ex
    ):  # a fresh worker
        run = await approve(engine, run)
    assert run.output == {"status": "sent"}
    assert len(ex["models"].calls) == 2  # replayed from history, not redrafted
    assert len(ex["connectors"].calls_for("list_overdue")) == 1
    await terminate_open(env, leftovers)


async def test_unknown_side_effect_outcome_needs_reconciliation(env):
    """Acceptance #15: a side-effecting call that crashed is not blindly repeated."""
    ex = reminder_executors(send=RuntimeError("worker died mid-call"))
    async with running(env, spec_of("invoice-reminders"), **ex) as engine:
        run = await approve(engine, await engine.start({"customer_id": "c_1"}))
        assert run.status is RunStatus.NEEDS_RECONCILIATION
        assert run.journal["send"]["status"] == "dispatched"
        run = await engine.reconcile(
            run.execution_id, "send", succeeded=True, output={"sent": True}
        )
    assert run.output == {"status": "sent"}
    assert len(ex["connectors"].calls_for("send")) == 1


async def test_cancel(env):
    async with running(env, spec_of("invoice-reminders"), **reminder_executors()) as engine:
        run = await engine.start({"customer_id": "c_1"})
        run = await engine.cancel(run.execution_id)
        assert run.status is RunStatus.CANCELLED
        assert run.error["reason"] == "cancelled"
        description = await env.client.get_workflow_handle(run.execution_id).describe()
    assert description.status is WorkflowExecutionStatus.COMPLETED


async def test_node_timeout_on_a_read_only_call(env):
    data = example("support-triage")
    find(data, "classify")["timeout_seconds"] = 1
    import time

    def slow(call):
        time.sleep(3)
        return {"category": "other", "urgent": False}

    ex = triage_executors(classify=slow)
    async with running(env, spec_of(data), **ex) as engine:
        run = await engine.start(TRIAGE_INPUT)
    assert run.status is RunStatus.FAILED
    assert run.error["code"] == "execution_timed_out"


async def test_a_cancelled_run_from_a_package_releases_its_sandbox(env):
    """The final activity runs after a cancellation too (ADR 0010 §7, #115)."""
    from agent_engine import RunContext

    class Sandboxes:
        def __init__(self):
            self.released = []

        async def release(self, tenant_id, execution_id):
            self.released.append((tenant_id, execution_id))

    sandboxes = Sandboxes()
    tenant = str(uuid.uuid4())
    async with running(
        env,
        spec_of("invoice-reminders"),
        context=RunContext(tenant, "alice"),
        sandboxes=sandboxes,
        **reminder_executors(),
    ) as engine:
        engine.package = "registry.example/acme/reminders@sha256:" + "b" * 64
        run = await engine.start({"customer_id": "c_1"})
        run = await engine.cancel(run.execution_id)
        await env.client.get_workflow_handle(run.execution_id).result()  # released, ended
    assert run.status is RunStatus.CANCELLED
    assert sandboxes.released == [(tenant, run.execution_id)]


async def test_a_run_cancelled_while_a_step_runs_is_cancelled_not_failed(env):
    """#207, found live: cancelled while its model call ran, a run ended failed
    ('internal_error: Cancelled'). A step that changes nothing outside passes the
    cancellation on."""
    import asyncio
    import time

    def slow(call):
        time.sleep(1.5)
        return {"category": "billing", "urgent": True}

    async with running(env, spec_of("support-triage"), **triage_executors(classify=slow)) as engine:
        execution_id = await engine.admit(TRIAGE_INPUT)
        await asyncio.sleep(0.5)  # the classify step is running
        run = await engine.cancel(execution_id)
    assert run.status is RunStatus.CANCELLED, run.error
    assert run.error["reason"] == "cancelled"


async def test_a_run_cancelled_while_a_write_runs_is_never_assumed_undone(env):
    """A write cancelled mid-flight may still have happened: the run needs
    reconciliation, never 'cancelled' as though nothing were done (§10)."""
    import asyncio
    import time

    def slow_send(call):
        time.sleep(1.5)
        return {"ticket_id": "T-1"}

    executors = triage_executors(file_ticket=slow_send)
    async with running(env, spec_of("support-triage"), **executors) as engine:
        execution_id = await engine.admit(TRIAGE_INPUT)
        await asyncio.sleep(0.6)  # past classify (instant), into file_ticket (a write)
        run = await engine.cancel(execution_id)
    # And the caller isn't left waiting for a run that waits for reconciliation.
    assert run.status is RunStatus.NEEDS_RECONCILIATION, run.status
    assert "reconcile" in run.error["message"]
    assert len(executors["connectors"].calls_for("file_ticket")) == 1


async def test_a_chat_agents_run_gets_its_conversation_on_temporal(env):
    """ADR 0020 §2: the gateway's snapshot of the conversation, carried in the run."""
    history = [
        {"role": "user", "text": "Hi", "at": "2026-11-25T10:00:00Z"},
        {"role": "agent", "text": "Hello! How can I help?", "at": "2026-11-25T10:00:02Z"},
    ]

    def answer(call):
        return {"reply": f"{len(call.input['earlier'])} before"}

    models = FakeModels({"classify": {"topic": "billing"}, "answer": answer})
    async with running(env, spec_of("support-chat"), models=models) as engine:
        run = await engine.start({"message": "I was charged twice"},
                                 conversation={"id": "cnv_1", "history": history})  # fmt: skip
    assert run.status is RunStatus.SUCCEEDED, run.error
    assert run.output == {"reply": "2 before", "topic": "billing", "needs_review": True}
    assert run.conversation == {"id": "cnv_1", "history": history}
