"""A2A push notifications, delivered durably (ADR 0016 §6, amended in #214).

The notification's shape is checked against the A2A SDK's own StreamResponse. Delivery
uses real Postgres, the Temporal test server, and a receiver on 127.0.0.1: reachable only
because each test's policy allows plain http and that one network explicitly.
"""

import json
import os

import pytest
from test_webhooks import INVOICES, LOCAL, own_env, receiver, tenancy
from worker_support import running, spec_of

from agent_engine import FakeConnectors, FakeModels, RunContext, RunStatus
from agent_worker.a2a_push import (
    STATES,
    PushDeliveries,
    aad,
    delivery_id,
    is_push,
    said,
    stream_response,
)
from agent_worker.encryption import InMemoryKeyService
from agent_worker.files import seal
from agent_worker.ids import scoped_id
from agent_worker.webhooks import DestinationPolicy

__all__ = ["own_env", "receiver", "tenancy"]  # the webhook tests' fixtures

DATABASE_URL = os.environ.get("AGENT_BUILDER_DATABASE_URL")
needs_db = pytest.mark.skipif(not DATABASE_URL, reason="set AGENT_BUILDER_DATABASE_URL")


def parsed(payload):
    """As an A2A client reads it: a StreamResponse, exactly one field set (§4.3.3)."""
    from a2a.types import StreamResponse
    from google.protobuf import json_format

    message = json_format.ParseDict(payload, StreamResponse())
    assert message.WhichOneof("payload") == "status_update"
    return message.status_update


# --- the notification ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("event", "data", "state", "words"),
    [
        ("run.finished", {"status": "succeeded"}, "TASK_STATE_COMPLETED", "GetTask has its result"),
        ("run.finished", {"status": "failed", "reason": "timeout"}, "TASK_STATE_FAILED",
         "failed (timeout)"),
        ("run.finished", {"status": "cancelled"}, "TASK_STATE_CANCELED", "cancelled"),
        ("run.waiting_for_approval", {"status": "waiting", "approval": {
            "approver_roles": ["finance_manager"]}}, "TASK_STATE_WORKING",
         "a finance_manager to approve it"),
        ("run.needs_reconciliation", {"status": "needs_reconciliation"}, "TASK_STATE_WORKING",
         "an operator to reconcile"),
    ],
)  # fmt: skip
def test_each_update_is_a_status_update_an_a2a_client_reads(event, data, state, words):
    from a2a.types import TaskState

    update = parsed(stream_response(run_id="exec_1", context_id="ctx-9", event_type=event,
                                    data=data, at="2026-11-25T12:00:00+00:00"))  # fmt: skip
    assert (update.task_id, update.context_id) == ("exec_1", "ctx-9")
    assert TaskState.Name(update.status.state) == state
    assert words in update.status.message.parts[0].text
    assert update.status.message.task_id == "exec_1"


def test_a_task_without_a_context_is_its_own_context():
    payload = stream_response(run_id="exec_1", context_id=None, event_type="run.finished",
                              data={"status": "succeeded"}, at="2026-11-25T12:00:00Z")  # fmt: skip
    update = parsed(payload)
    assert update.context_id == "exec_1"


def test_the_states_are_the_gateways():
    """One mapping, kept in two places (the gateway can't be imported by the worker)."""
    from a2a.types import TaskState

    from agent_gateway.a2a_tasks import STATES as GATEWAY

    assert {status: TaskState.Name(state) for status, state in GATEWAY.items()} == STATES


def test_an_update_never_carries_the_output():
    payload = stream_response(run_id="exec_1", context_id=None, event_type="run.finished",
                              data={"status": "succeeded", "output": {"secret": "x"}},
                              at="2026-11-25T12:00:00Z")  # fmt: skip
    assert "secret" not in json.dumps(payload)


def test_push_deliveries_are_told_from_webhook_deliveries_by_their_id():
    assert is_push(delivery_id("exec_1", "cfg", "exec_1:run.finished"))
    assert not is_push("whd_0123")
    assert delivery_id("r", "c", "e") != delivery_id("r", "c2", "e")
    assert said("run.waiting_for_approval", {}) == (
        "waiting on a an approver to approve it in the approvals inbox"
    )


# --- delivering ---------------------------------------------------------------------------

KEYS = InMemoryKeyService()


async def push_config(tenancy, run_id, url, *, config_id="cfg-1", token="tok-1",  # noqa: S107
                      scheme="Bearer", credentials="cred-1"):  # fmt: skip
    """A config as the gateway keeps it: what authenticates the notifications sealed."""
    sealed = await seal(json.dumps({"token": token, "credentials": credentials}).encode(), KEYS,
                        aad(tenancy["tenant"], run_id, config_id))  # fmt: skip
    async with tenancy["db"].tenant(tenancy["tenant"]) as conn:
        await conn.execute(
            """INSERT INTO a2a_push_configs (tenant_id, run_id, id, owner_id, agent_id,
                   context_id, url, auth_scheme, sealed, expires_at)
               VALUES (app_tenant(), $1, $2, 'alice', 'invoice-reminders', 'ctx-7', $3, $4, $5,
                       now() + interval '30 days')""",
            run_id, config_id, url, scheme, sealed,
        )  # fmt: skip
    return config_id


def reminders(send=None):
    return {
        "models": FakeModels({"draft": lambda c: {"subject": "Invoice", "body": "."}}),
        "connectors": FakeConnectors({"list_overdue": INVOICES, "send": send or {"sent": True}}),
    }


async def approve(engine, run):
    pending = run.pending[0]
    return await engine.approve(
        run.execution_id, pending["instance"], token=pending["token"], decision="approved",
        approver="fin", role="finance_manager", payload_hash=pending["payload_hash"],
    )  # fmt: skip


async def pushed(env, tenancy, run_id, config_id, event_id):
    if event_id.endswith(":run.finished"):  # recorded as the run's workflow closes
        await env.client.get_workflow_handle(run_id).result()
    did = delivery_id(run_id, config_id, event_id)
    result = await env.client.get_workflow_handle(scoped_id("whd", tenancy["tenant"], did)).result()
    async with tenancy["db"].tenant(tenancy["tenant"]) as conn:
        row = await conn.fetchrow("SELECT * FROM a2a_push_deliveries WHERE id = $1", did)
    return result, row


def worker(env, tenancy, executors, policy=LOCAL):
    ctx = RunContext(tenant_id=tenancy["tenant"], principal_id="alice")
    return running(env, spec_of("invoice-reminders"), context=ctx,
                   pushes=PushDeliveries(tenancy["db"], KEYS, policy, backoff_seconds=0.01),
                   **executors)  # fmt: skip


@needs_db
async def test_a_tasks_end_is_pushed_with_its_callers_auth_and_without_its_output(
    env, tenancy, receiver
):
    async with worker(env, tenancy, reminders()) as engine:
        run = await engine.start({"customer_id": "c_1"})
        assert run.status is RunStatus.WAITING
        config = await push_config(tenancy, run.execution_id, receiver["url"])
        run = await approve(engine, run)
        assert run.status is RunStatus.SUCCEEDED
        result, row = await pushed(env, tenancy, run.execution_id, config,
                                   f"{run.execution_id}:run.finished")  # fmt: skip
    assert result["delivered"] and result["attempts"] == 1
    assert (row["status"], row["attempts"], row["last_status"]) == ("delivered", 1, 200)
    [request] = receiver["received"]  # the waiting came before the config: not pushed
    assert request["headers"]["X-A2A-Notification-Token"] == "tok-1"
    assert request["headers"]["Authorization"] == "Bearer cred-1"
    body = json.loads(request["body"])
    update = parsed(body)
    assert (update.task_id, update.context_id) == (run.execution_id, "ctx-7")
    assert "subject" not in request["body"].decode()  # the output: GetTask's, not this


@needs_db
async def test_a_task_needing_an_operator_is_pushed(env, tenancy, receiver):
    async with worker(env, tenancy, reminders(send=RuntimeError("died mid-call"))) as engine:
        run = await engine.start({"customer_id": "c_1"})
        config = await push_config(tenancy, run.execution_id, receiver["url"])
        run = await approve(engine, run)
        assert run.status is RunStatus.NEEDS_RECONCILIATION
        result, _ = await pushed(env, tenancy, run.execution_id, config,
                                 f"{run.execution_id}:run.needs_reconciliation:send")  # fmt: skip
    assert result["delivered"]
    update = parsed(json.loads(receiver["received"][0]["body"]))
    assert "operator" in update.status.message.parts[0].text


@needs_db
async def test_a_deleted_config_gets_nothing(env, tenancy, receiver):
    async with worker(env, tenancy, reminders()) as engine:
        run = await engine.start({"customer_id": "c_1"})
        await push_config(tenancy, run.execution_id, receiver["url"])
        async with tenancy["db"].tenant(tenancy["tenant"]) as conn:
            await conn.execute("DELETE FROM a2a_push_configs")
        run = await approve(engine, run)
        assert run.status is RunStatus.SUCCEEDED
    async with tenancy["db"].tenant(tenancy["tenant"]) as conn:
        assert await conn.fetchval("SELECT count(*) FROM a2a_push_deliveries") == 0
    assert receiver["received"] == []


@needs_db
async def test_a_private_destination_is_never_reached_at_delivery(env, tenancy, receiver):
    strict = DestinationPolicy(allow_http=True)  # no internal networks allowed
    async with worker(env, tenancy, reminders(), policy=strict) as engine:
        run = await engine.start({"customer_id": "c_1"})
        config = await push_config(tenancy, run.execution_id, receiver["url"])
        await approve(engine, run)
        result, row = await pushed(env, tenancy, run.execution_id, config,
                                   f"{run.execution_id}:run.finished")  # fmt: skip
    assert receiver["received"] == []
    assert result["given_up"] and "may not reach" in row["last_error"]


@needs_db
async def test_credentials_moved_to_another_config_never_open(tenancy, receiver):
    """Bound to tenant, task and config: copied onto another config, they don't decrypt,
    and nothing is sent."""
    await push_config(tenancy, "exec_a", receiver["url"], config_id="mine")
    async with tenancy["db"].tenant(tenancy["tenant"]) as conn:
        await conn.execute(
            """INSERT INTO a2a_push_configs (tenant_id, run_id, id, owner_id, agent_id, url,
                   auth_scheme, sealed, expires_at)
               SELECT tenant_id, run_id, 'theirs', 'mallory', agent_id, url, auth_scheme,
                      sealed, expires_at FROM a2a_push_configs WHERE id = 'mine'"""
        )
    pushes = PushDeliveries(tenancy["db"], KEYS, LOCAL)
    [did] = [d for d in await pushes.record(
        tenancy["tenant"], event_id="exec_a:run.finished", event_type="run.finished",
        execution_id="exec_a", created_at="2026-11-25T12:00:00Z", data={"status": "succeeded"},
    ) if d == delivery_id("exec_a", "theirs", "exec_a:run.finished")]  # fmt: skip
    outcome = await pushes.attempt(tenancy["tenant"], did, 1)
    assert not outcome.delivered and "don't open" in outcome.error
    assert receiver["received"] == []


@needs_db
async def test_only_the_runs_own_events_are_pushed(tenancy, receiver):
    """An emit is the agent's event, for the tenant's webhooks: never a push."""
    await push_config(tenancy, "exec_b", receiver["url"])
    pushes = PushDeliveries(tenancy["db"], KEYS, LOCAL)
    common = {"execution_id": "exec_b", "created_at": "2026-11-25T12:00:00Z", "data": {}}
    assert await pushes.record(tenancy["tenant"], event_id="e1", event_type="agent.emit",
                               **common) == []  # fmt: skip
    assert await pushes.record(tenancy["tenant"], event_id="e2", event_type="run.finished",
                               **common) != []  # fmt: skip
    assert await pushes.record(tenancy["tenant"], event_id="e3", event_type="run.finished",
                               **{**common, "execution_id": "exec_other"}) == []  # fmt: skip
