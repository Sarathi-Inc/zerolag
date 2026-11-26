"""A Gmail trigger (ADR 0018 §5, #242), end to end: polled on the run workers through
the connector's own actions, from a saved position, one run per new message that
matches, as its owner. The mailbox answers as the vetted piece does."""

import asyncio
import time
from datetime import datetime

import pytest
from test_trigger_poll import Mailbox

from .test_runs import as_role, connection
from .test_triggers import env, owner, triggers

__all__ = ["env"]

SPEC = {
    "schema_version": "0.2.0",
    "id": "inbox-triage",
    "version": "1.0.0",
    "metadata": {"name": "Inbox triage", "description": "Reads a new support email.",
                 "owner": "support"},
    "contract": {
        "input": {"type": "object", "required": ["message_id"], "additionalProperties": False,
                  "properties": {"message_id": {"type": "string"},
                                 "subject": {"type": "string"}}},
        "output": {"type": "object", "required": ["subject"],
                   "properties": {"subject": {"type": "string"}}},
    },
    "connectors": {"mail": {"connector_id": "gmail", "version": "1.0.0",
                            "actions": ["messages.get"],
                            "scopes": ["https://www.googleapis.com/auth/gmail.readonly"]}},
    "permissions": {"connector_actions": ["mail.messages.get"]},
    "limits": {"max_duration_seconds": 300, "max_cost_credits": 1, "max_model_tokens": 1,
               "max_connector_calls": 3, "max_parallel_nodes": 1, "max_payload_bytes": 262144,
               "max_nesting_depth": 1, "max_expression_length": 200, "max_expression_depth": 8},
    "workflow": {"nodes": [
        {"id": "start", "type": "start", "on_success": "read"},
        {"id": "read", "type": "connector", "connector": "mail", "action": "messages.get",
         "input": {"message_id": {"ref": "input.message_id"}},
         "output_schema": {"type": "object", "required": ["subject"],
                           "properties": {"subject": {"type": "string"}}},
         "on_success": "done"},
        {"id": "done", "type": "end", "output": {"subject": {"ref": "nodes.read.output.subject"}}},
    ]},
    "triggers": {"support": {
        "gmail": {"connector": "mail", "labels": ["INBOX", "UNREAD"],
                  # Daily: Temporal aligns intervals to the clock, so a 5-minute one
                  # would also fire by itself, now and then, while a test runs.
                  "subject_contains": "refund", "every_minutes": 1440},
        "input": {"message_id": {"ref": "trigger.message.id"},
                  "subject": {"ref": "trigger.message.subject"}},
    }},
}  # fmt: skip


async def published(gateway):
    publisher = as_role(gateway, "owner", "admin")
    made = await gateway["client"].post("/v1/agents", headers=publisher, json={"spec": SPEC})
    assert made.status_code == 201, made.text
    gmail = await connection(gateway, "gmail")
    bound = await gateway["client"].put("/v1/agents/inbox-triage/bindings", headers=publisher,
                                        json={"bindings": {"mail": gmail}})  # fmt: skip
    assert bound.status_code == 200, bound.text
    return gmail


async def poll(gateway, env, store, n=None, timeout=30.0):
    """Fire the poll now, wait for that firing's workflow to finish, and return the
    trigger's firings (newest first)."""
    from agent_gateway.triggers import schedule_id

    handle = env.client.get_schedule_handle(schedule_id(gateway["acme"], "inbox-triage", "support"))
    before = len((await handle.describe()).info.recent_actions)
    await asyncio.sleep(1.1)  # a new second: a new firing
    await handle.trigger()
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        recent = (await handle.describe()).info.recent_actions
        if len(recent) > before:
            await env.client.get_workflow_handle(recent[-1].action.workflow_id).result()
            return await store.firings(gateway["acme"], "inbox-triage", "support", 50)
        await asyncio.sleep(0.2)
    pytest.fail(f"the poll didn't fire in {timeout}s")


async def test_new_matching_mail_starts_one_run_each_as_the_owner(gateway, env):
    mail = Mailbox(latest="4100")
    gmail = await published(gateway)
    client = gateway["client"]
    async with triggers(gateway, env, connectors=mail) as (store, _):
        await client.get("/v1/whoami", headers=owner(gateway))
        on = await client.post("/v1/agents/inbox-triage/triggers/support/enable",
                               headers=owner(gateway))  # fmt: skip
        assert on.status_code == 200, on.text
        from agent_gateway.triggers import schedule_id

        described = await env.client.get_schedule_handle(
            schedule_id(gateway["acme"], "inbox-triage", "support")).describe()  # fmt: skip
        assert described.schedule.spec.intervals[0].every.total_seconds() == 86400

        [first] = await poll(gateway, env, store)  # turned on: from now, nothing run
        assert first["outcome"] == "skipped" and "from now" in first["reason"]
        row = await store.get(gateway["acme"], "inbox-triage", "support")
        assert row.position == {"history_id": "4100"}
        assert row.last_check == "counting new mail from now"  # #277
        assert [c[0] for c in mail.calls] == ["profile.get"] and mail.calls[0][2] == gmail

        quiet = await poll(gateway, env, store)  # nothing new: no firing, but it checked
        assert quiet == [first]
        seen = await client.get("/v1/agents/inbox-triage/triggers/support",
                                headers=owner(gateway))  # fmt: skip
        assert seen.json()["last_check"] == "nothing new"
        checked = datetime.fromisoformat(seen.json()["last_checked_at"])
        assert checked > row.last_checked_at

        mail.receive("4105", "m1", ["INBOX", "UNREAD"])  # matches
        mail.receive("4106", "m2", ["INBOX"])  # read already
        mail.receive("4107", "m3", ["INBOX", "UNREAD"], subject="Newsletter")
        firings = await poll(gateway, env, store)
        [run] = [f for f in firings if f["run_id"]]
        row = await store.get(gateway["acme"], "inbox-triage", "support")
        assert row.last_check == "1 new matching email"  # m2 and m3 didn't match
        assert run["key"] == "trigger:inbox-triage/support:msg:m1"
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            seen = (await client.get(f"/v1/runs/{run['run_id']}", headers=owner(gateway))).json()
            if seen["status"] == "succeeded":
                break
            await asyncio.sleep(0.3)
        assert seen["status"] == "succeeded" and seen["channel"] == "trigger"
        assert seen["principal_id"] == "olga"
        result = await client.get(f"/v1/runs/{run['run_id']}/result", headers=owner(gateway))
        assert result.json()["output"] == {"subject": "Refund please"}  # the run read m1 itself
        row = await store.get(gateway["acme"], "inbox-triage", "support")
        assert row.position == {"history_id": "4107"}

        # Seen again (a position put back): the same message never starts a second run.
        await store.save_position(
            gateway["acme"], "inbox-triage", "support", {"history_id": "4100"}
        )
        firings = await poll(gateway, env, store)
        runs = {f["run_id"] for f in firings if f["run_id"]}
        assert runs == {run["run_id"]}

        # A position Gmail no longer keeps: from now again, and the gap is said.
        mail.lost = True
        firings = await poll(gateway, env, store)
        assert "mail in between was missed" in firings[0]["reason"]
        row = await store.get(gateway["acme"], "inbox-triage", "support")
        assert row.last_check.startswith("Gmail had lost its place")
        mail.lost = False
        row = await store.get(gateway["acme"], "inbox-triage", "support")
        assert row.position == {"history_id": "4107"}  # the mailbox's latest


async def test_a_poll_gmail_refuses_counts_as_a_failure_and_three_pause_it(gateway, env):
    from agent_engine import NodeError
    from agent_spec import CanonicalError

    class Refusing(Mailbox):
        def run(self, call):
            if call.action == "profile.get" and not self.calls:
                self.calls.append(call.action)
                return super().run(call)
            raise NodeError(CanonicalError.NOT_AUTHENTICATED, "invalid authentication credentials")

    await published(gateway)
    client = gateway["client"]
    async with triggers(gateway, env, connectors=Refusing(latest="10")) as (store, _):
        await client.get("/v1/whoami", headers=owner(gateway))
        await client.post("/v1/agents/inbox-triage/triggers/support/enable", headers=owner(gateway))
        await poll(gateway, env, store)  # from now
        for _ in range(3):
            firings = await poll(gateway, env, store)
            assert firings[0]["outcome"] == "refused" and "the poll failed" in firings[0]["reason"]
        row = await store.get(gateway["acme"], "inbox-triage", "support")
        assert row.last_check.startswith("couldn't check: ") and "authentication" in row.last_check
        assert row.state == "paused" and "3 firings in a row failed" in row.paused_reason


async def test_a_poll_rechecks_its_owner_first(gateway, env):
    mail = Mailbox(latest="10")
    await published(gateway)
    client = gateway["client"]
    async with triggers(gateway, env, connectors=mail) as (store, _):
        await client.get("/v1/whoami", headers=owner(gateway))
        await client.post("/v1/agents/inbox-triage/triggers/support/enable", headers=owner(gateway))
        async with gateway["db"].tenant(gateway["acme"]) as conn:
            await conn.execute("UPDATE triggers SET authorized_until = now() - interval '1 s'")
        [firing] = await poll(gateway, env, store)
        assert firing["outcome"] == "refused" and "authorization lapsed" in firing["reason"]
        assert mail.calls == []  # Gmail was never asked: the owner couldn't run it
        assert (await store.get(gateway["acme"], "inbox-triage", "support")).state == "paused"


async def test_a_pooled_tenants_polls_run_on_its_pool():
    from agent_gateway.trigger_worker import TriggerActivities
    from platform_db.callers import TenantLimits

    class Callers:
        def __init__(self, pool):
            self.pool = pool

        async def limits(self, tenant_id):
            return TenantLimits(None, None, {}, self.pool)

    class Runs:
        task_queue = "agents-standard"

    runs = Runs()
    acts = TriggerActivities(store=None, runs=runs, index=None, reauthorizer=None)
    runs.callers = Callers("acme")
    assert await acts._queue("t1") == "agents-standard.acme"  # never the shared workers
    runs.callers = Callers(None)
    assert await acts._queue("t1") == "agents-standard"
