"""Webhook events from runs, delivered durably (ADR 0012 §7, #142, acceptance #27).

Real Postgres, the Temporal test server, and a receiver on 127.0.0.1: reachable only
because each test's policy allows plain http and that one network explicitly.
"""

import json
import os
import threading
import uuid
from contextlib import asynccontextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import pytest_asyncio
from worker_support import running, spec_of

from agent_engine import FakeConnectors, FakeModels, RunContext, RunStatus
from agent_worker.ids import scoped_id
from agent_worker.webhooks import DestinationPolicy, WebhookDeliveries, delivery_id, verify

DATABASE_URL = os.environ.get("AGENT_BUILDER_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="set AGENT_BUILDER_DATABASE_URL")
TRIAGE = {"message": "I was charged twice", "customer_email": "a@example.com"}
INVOICES = {"invoices": [{"invoice_id": "i1", "amount_due": 1.0, "currency": "USD"}]}
LOCAL = DestinationPolicy(allow_http=True, allowed_networks=["127.0.0.0/8"])


@pytest_asyncio.fixture(scope="module", name="env")
async def own_env():
    """These tests' own test server. A run that finishes after starting a delivery
    workflow leaves the time-skipping test server unable to skip time: on the session's
    shared server, later tests' timers would hang. (Real Temporal doesn't skip time.)"""
    from temporalio.testing import WorkflowEnvironment

    from agent_worker.client import register_search_attributes

    async with await WorkflowEnvironment.start_time_skipping() as environment:
        await register_search_attributes(environment.client)
        yield environment


@pytest.fixture
def receiver():
    received, answers = [], {"status": 200}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            received.append({"headers": dict(self.headers), "body": body})
            self.send_response(answers["status"])
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield {"url": f"http://127.0.0.1:{server.server_address[1]}/hook", "received": received,
           "answers": answers}  # fmt: skip
    server.shutdown()


@pytest_asyncio.fixture
async def tenancy():
    from agent_connections.secrets import InMemorySecretStore
    from platform_db import Database, connect, migrate

    schema = f"test_{uuid.uuid4().hex[:12]}"
    await migrate(DATABASE_URL, schema=schema)
    db = await Database.connect(DATABASE_URL, schema=schema, role="agent_builder_app")
    tenant = await db.create_tenant("Acme")
    yield {"db": db, "tenant": tenant, "secrets": InMemorySecretStore()}
    await db.close()
    conn = await connect(DATABASE_URL)
    try:
        await conn.execute(f'DROP SCHEMA "{schema}" CASCADE')
    finally:
        await conn.close()


async def webhook(tenancy, url, events, include_output=False, secret="s3cret"):  # noqa: S107 - a test's
    async with tenancy["db"].tenant(tenancy["tenant"]) as conn:
        hook = str(
            await conn.fetchval(
                """INSERT INTO webhooks (tenant_id, url, events, include_output, created_by)
                   VALUES (app_tenant(), $1, $2, $3, 'alice') RETURNING id""",
                url,
                events,
                include_output,
            )
        )
    await tenancy["secrets"].write(f"{tenancy['tenant']}/{hook}", {"secret": secret})
    return hook


@asynccontextmanager
async def worker(env, tenancy, spec, executors, policy=LOCAL):
    # A short backoff: the same bounded, doubling schedule, in real time.
    deliveries = WebhookDeliveries(tenancy["db"], tenancy["secrets"], policy, backoff_seconds=0.01)
    ctx = RunContext(tenant_id=tenancy["tenant"], principal_id="alice")
    async with running(env, spec_of(spec), context=ctx, webhooks=deliveries, **executors) as e:
        yield e


async def delivered(env, tenancy, hook, event_id):
    """Wait for one delivery's workflow, while the worker is still up."""
    did = delivery_id(hook, event_id)
    handle = env.client.get_workflow_handle(scoped_id("whd", tenancy["tenant"], did))
    result = await handle.result()
    async with tenancy["db"].tenant(tenancy["tenant"]) as conn:
        row = await conn.fetchrow("SELECT * FROM webhook_deliveries WHERE id = $1", did)
    return result, row


def triage_executors():
    return {
        "models": FakeModels({"classify": {"category": "billing", "urgent": True}}),
        "connectors": FakeConnectors({"file_ticket": {"ticket_id": "T-1"}}),
    }


async def test_a_finished_run_is_delivered_once_signed_without_its_output(env, tenancy, receiver):
    plain = await webhook(tenancy, receiver["url"], ["run.finished"])
    full = await webhook(tenancy, receiver["url"], ["run.finished"], include_output=True)
    other = await webhook(tenancy, receiver["url"], ["run.waiting_for_approval"])
    async with worker(env, tenancy, "support-triage", triage_executors()) as engine:
        run = await engine.start(TRIAGE)
        await env.client.get_workflow_handle(run.execution_id).result()
        event = f"{run.execution_id}:run.finished"
        result, row = await delivered(env, tenancy, plain, event)
        await delivered(env, tenancy, full, event)
    assert result["delivered"] and result["attempts"] == 1
    assert (row["status"], row["attempts"], row["last_status"]) == ("delivered", 1, 200)
    assert len(receiver["received"]) == 2  # one each; nothing for the approval-only webhook
    by_output = {}
    for request in receiver["received"]:
        headers, body = request["headers"], request["body"]
        assert verify("s3cret", headers["Agent-Builder-Signature"], body)
        assert headers["Agent-Builder-Event"] == "run.finished"
        assert headers["Agent-Builder-Event-Id"] == event
        payload = json.loads(body)
        assert payload["data"]["status"] == "succeeded" and payload["attempt"] == 1
        by_output["output" in payload["data"]] = payload
    assert by_output[True]["data"]["output"] == {"category": "billing", "ticket_filed": True}
    assert "output" not in by_output[False]["data"]  # not asked for, not sent
    async with tenancy["db"].tenant(tenancy["tenant"]) as conn:
        assert (
            await conn.fetchval(
                "SELECT count(*) FROM webhook_deliveries WHERE webhook_id = $1::uuid", other
            )
            == 0
        )


def reminder_executors(send=None):
    return {
        "models": FakeModels({"draft": lambda c: {"subject": "Invoice", "body": "."}}),
        "connectors": FakeConnectors({"list_overdue": INVOICES, "send": send or {"sent": True}}),
    }


async def test_a_run_waiting_for_approval_is_delivered(env, tenancy, receiver):
    hook = await webhook(tenancy, receiver["url"], ["run.waiting_for_approval"])
    async with worker(env, tenancy, "invoice-reminders", reminder_executors()) as engine:
        run = await engine.start({"customer_id": "c_1"})
        assert run.status is RunStatus.WAITING
        instance = run.pending[0]["instance"]
        result, _ = await delivered(
            env, tenancy, hook, f"{run.execution_id}:run.waiting_for_approval:{instance}"
        )
    assert result["delivered"]
    payload = json.loads(receiver["received"][0]["body"])
    assert payload["data"]["status"] == "waiting"
    approval = payload["data"]["approval"]
    assert approval["approver_roles"] == ["finance_manager"] and approval["payload_hash"]
    assert "approval_payload" not in payload["data"]  # the drafts stay private
    assert "token" not in json.dumps(payload)  # the approval token never leaves


async def test_a_run_needing_reconciliation_is_delivered(env, tenancy, receiver):
    hook = await webhook(tenancy, receiver["url"], ["run.needs_reconciliation"])
    executors = reminder_executors(send=RuntimeError("the worker died mid-call"))
    async with worker(env, tenancy, "invoice-reminders", executors) as engine:
        run = await engine.start({"customer_id": "c_1"})
        pending = run.pending[0]
        run = await engine.approve(
            run.execution_id,
            pending["instance"],
            token=pending["token"],
            decision="approved",
            approver="fin",
            role="finance_manager",
            payload_hash=pending["payload_hash"],
        )
        assert run.status is RunStatus.NEEDS_RECONCILIATION
        result, _ = await delivered(
            env, tenancy, hook, f"{run.execution_id}:run.needs_reconciliation:send"
        )
    assert result["delivered"]
    assert json.loads(receiver["received"][0]["body"])["type"] == "run.needs_reconciliation"


async def test_a_failing_receiver_gets_bounded_retries_then_is_given_up_on(env, tenancy, receiver):
    receiver["answers"]["status"] = 503
    hook = await webhook(tenancy, receiver["url"], ["run.finished"])
    async with worker(env, tenancy, "support-triage", triage_executors()) as engine:
        run = await engine.start(TRIAGE)
        await env.client.get_workflow_handle(run.execution_id).result()
        result, row = await delivered(env, tenancy, hook, f"{run.execution_id}:run.finished")
    assert result["given_up"] and result["attempts"] == 8
    assert len(receiver["received"]) == 8  # with durable backoff between them
    assert [r["headers"]["Agent-Builder-Delivery-Attempt"] for r in receiver["received"]] == [
        str(n) for n in range(1, 9)
    ]
    assert (row["status"], row["attempts"], row["last_status"]) == ("failed", 8, 503)


async def test_a_private_destination_is_never_reached_at_delivery(env, tenancy, receiver):
    """#27: registered somehow, it's refused again at every delivery, after resolution."""
    hook = await webhook(tenancy, receiver["url"], ["run.finished"])
    strict = DestinationPolicy(allow_http=True)  # no internal networks allowed
    async with worker(env, tenancy, "support-triage", triage_executors(), policy=strict) as engine:
        run = await engine.start(TRIAGE)
        await env.client.get_workflow_handle(run.execution_id).result()
        result, row = await delivered(env, tenancy, hook, f"{run.execution_id}:run.finished")
    assert receiver["received"] == []
    assert result["given_up"] and "may not reach" in row["last_error"]


# --- an emit is an agent.emit event (#200) ------------------------------------------------


async def shipped_run(engine):
    run = await engine.start({"order_id": "o_1", "priority": "express"})
    [pending] = run.pending
    return await engine.signal(
        run.execution_id,
        "wait_express",
        token=pending["token"],
        signal="order_shipped",
        payload={"carrier": "DHL"},
    )


async def test_an_emit_is_delivered_signed_with_what_the_agent_sent(env, tenancy, receiver):
    """An emit's payload is the event: a webhook that takes agent.emit gets it, even one
    that didn't ask for runs' outputs."""
    from agent_engine import RecordingEmitter

    hook = await webhook(tenancy, receiver["url"], ["agent.emit"])
    finished = await webhook(tenancy, receiver["url"], ["run.finished"])
    logged = RecordingEmitter()  # the old path: never used for a tenant's run now
    executors = {"emitter": logged}
    async with worker(env, tenancy, "order-status-follow-up", executors) as engine:
        run = await shipped_run(engine)
        assert run.status is RunStatus.SUCCEEDED, run.error
        assert run.output == {"order_id": "o_1", "outcome": "shipped"}
        # Settled isn't closed: run.finished is recorded as the workflow ends.
        await env.client.get_workflow_handle(run.execution_id).result()
        async with tenancy["db"].tenant(tenancy["tenant"]) as conn:
            event = await conn.fetchval(
                "SELECT event_id FROM webhook_deliveries WHERE event_type = 'agent.emit'"
            )
        assert event.startswith(f"{run.execution_id}:agent.emit:")  # the step's own ID
        result, row = await delivered(env, tenancy, hook, event)
        await delivered(env, tenancy, finished, f"{run.execution_id}:run.finished")
    assert logged.calls == []
    assert result["delivered"] and row["event_type"] == "agent.emit"
    [emit] = [
        r for r in receiver["received"] if r["headers"]["Agent-Builder-Event"] == "agent.emit"
    ]
    assert verify("s3cret", emit["headers"]["Agent-Builder-Signature"], emit["body"])
    payload = json.loads(emit["body"])
    assert payload["type"] == "agent.emit" and payload["id"] == event
    data = payload["data"]
    assert (data["agent_id"], data["node_id"], data["destination"]) == (
        "order-status-follow-up", "announce", "webhook"
    )  # fmt: skip
    assert data["payload"] == {"order_id": "o_1", "event": "order.shipped"}
    assert data["run_id"] == run.execution_id
    async with tenancy["db"].tenant(tenancy["tenant"]) as conn:
        count = await conn.fetchval(
            "SELECT count(*) FROM webhook_deliveries WHERE event_type = 'agent.emit'"
        )
    assert count == 1  # once, whatever the replays


async def test_an_emit_with_no_webhook_to_take_it_fails_and_says_so(env, tenancy, receiver):
    from agent_engine import RecordingEmitter

    await webhook(tenancy, receiver["url"], ["run.finished"])  # not for emits
    logged = RecordingEmitter()
    async with worker(env, tenancy, "order-status-follow-up", {"emitter": logged}) as engine:
        run = await shipped_run(engine)
    assert run.status is RunStatus.FAILED
    assert run.error["code"] == "connection_required"
    assert "no webhook takes agent.emit events" in run.error["message"]
    assert logged.calls == []  # never reported sent


def test_the_delivery_log_hides_what_an_emit_sent():
    from agent_worker.webhooks import redacted

    data = {"node_id": "send", "destination": "webhook", "payload": {"reply": "Hi"}}
    event = {"id": "e", "type": "agent.emit", "data": data}
    shown = redacted(event)
    assert shown["data"]["payload"] == "[redacted]"
    assert (shown["data"]["node_id"], shown["data"]["destination"]) == ("send", "webhook")
    assert event["data"]["payload"] == {"reply": "Hi"}  # the event itself is untouched
