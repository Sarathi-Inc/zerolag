"""The REST API's runs (ADR 0012 §4-5, #139; acceptance #16, #22, #24).

Real Postgres, a real Temporal test server and worker, and the gateway in front: only
model and connector calls are fakes.
"""

import asyncio
import contextlib
import os
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path

import pytest
import pytest_asyncio
import yaml

from agent_engine import FakeConnectors, FakeModels

DATABASE_URL = os.environ.get("AGENT_BUILDER_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="set AGENT_BUILDER_DATABASE_URL")
EXAMPLES = Path(__file__).resolve().parents[3] / "examples"
TRIAGE = {"message": "I was charged twice", "customer_email": "a@example.com"}
INVOICES = {"invoices": [{"invoice_id": "inv_1", "amount_due": 10.0, "currency": "USD"}]}


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


def example(name):
    return yaml.safe_load((EXAMPLES / f"{name}.yaml").read_text())


@pytest_asyncio.fixture(scope="session")
async def temporal():
    from temporalio.testing import WorkflowEnvironment

    from agent_worker.client import register_search_attributes

    async with await WorkflowEnvironment.start_time_skipping() as env:
        await register_search_attributes(env.client)
        yield env


async def finish_ended(temporal, execution_ids, timeout=30.0):
    from temporalio.client import WorkflowExecutionStatus
    from temporalio.service import RPCError

    from agent_worker.workflow import AgentRunWorkflow

    for execution_id in execution_ids:
        handle = temporal.client.get_workflow_handle(execution_id)
        try:
            if (await handle.describe()).status != WorkflowExecutionStatus.RUNNING:
                continue
            record = await handle.query(AgentRunWorkflow.get_record)
        except RPCError:
            continue
        if record and record.get("status") in ("succeeded", "failed", "cancelled"):
            with contextlib.suppress(Exception):
                await asyncio.wait_for(handle.result(), timeout)


def triage_models(classify=None):
    return FakeModels({"classify": classify or {"category": "billing", "urgent": True}})


@asynccontextmanager
async def stack(gateway, temporal, *, models=None, connectors=None, sync_budget=10.0, callers=None,
                pushes=None):  # fmt: skip
    """The gateway's runs wired to a worker on its own task queue."""
    from agent_gateway.runs import Runs
    from agent_worker import build_worker
    from platform_db.runs import RunIndex

    queue = f"q-{uuid.uuid4().hex[:8]}"
    index = RunIndex(gateway["db"])
    registry = gateway["app"].state.registry
    gateway["app"].state.runs = Runs(
        registry,
        temporal.client,
        index,
        task_queue=queue,
        sync_budget=sync_budget,
        callers=callers,
    )
    executors = {
        "models": models or triage_models(),
        "connectors": connectors or FakeConnectors({"file_ticket": {"ticket_id": "T-1"}}),
    }
    async with build_worker(
        temporal.client, task_queue=queue, runs=index, max_cached_workflows=0, pushes=pushes,
        **executors,
    ):  # fmt: skip
        yield executors
        # Ended runs finish their final activities while the worker is still here: an
        # activity left without a worker holds the test server's time skipping.
        ids = []
        for tenant in (gateway["acme"], gateway["globex"]):
            rows, _ = await index.search(tenant, limit=100)
            ids += [r.execution_id for r in rows]
        await finish_ended(temporal, ids)


def as_role(gateway, *roles, sub="alice-subject", organization="acme"):
    return bearer(
        gateway["issuer"].token(
            realm_access={"roles": list(roles)}, sub=sub, organization=[organization]
        )
    )


async def connection(gateway, connector, tenant=None):
    async with gateway["db"].tenant(tenant or gateway["acme"]) as conn:
        return str(
            await conn.fetchval(
                """INSERT INTO connections (tenant_id, connector_id, auth_type, display_name,
                       created_by, status) VALUES (app_tenant(), $1, 'api_key', $1, 'alice',
                       'active') RETURNING id""",
                connector,
            )
        )


async def published(gateway, name, *, bind=True, spec=None):
    """Publish an example and bind each of its connectors."""
    spec = spec or example(name)
    client, owner = gateway["client"], as_role(gateway, "owner", "admin")
    made = await client.post("/v1/agents", headers=owner, json={"spec": spec})
    assert made.status_code == 201, made.text
    if bind:
        bindings = {
            n: await connection(gateway, use["connector_id"])
            for n, use in spec.get("connectors", {}).items()
            if use["connector_id"] != "platform"
        }
        done = await client.put(
            f"/v1/agents/{spec['id']}/bindings", headers=owner, json={"bindings": bindings}
        )
        assert done.status_code == 200, done.text
    return spec


async def start(gateway, agent_id, input, headers=None, **kw):
    return await gateway["client"].post(
        f"/v1/agents/{agent_id}/runs",
        headers=headers or as_role(gateway, "member"),
        json={"input": input},
        **kw,
    )


# --- create_run, get_run, get_result -----------------------------------------------------


async def test_a_member_runs_an_agent_and_reads_its_result(gateway, temporal):
    await published(gateway, "support-triage")
    async with stack(gateway, temporal) as ex:
        made = await start(gateway, "support-triage", TRIAGE)
        assert made.status_code == 201, made.text
        run = made.json()
        assert (run["status"], run["reason"], run["agent_version"]) == ("succeeded", None, "1.0.0")
        assert run["deadline_at"] and run["started_at"] and run["principal_id"] == "alice-subject"
        assert run["channel"] == "rest"  # #191
        member = as_role(gateway, "member")
        got = await gateway["client"].get(f"/v1/runs/{run['id']}", headers=member)
        assert got.json()["status"] == "succeeded" and got.json()["channel"] == "rest"
        listed = (await gateway["client"].get("/v1/runs", headers=member)).json()["runs"]
        assert [r["channel"] for r in listed] == ["rest"]
        result = await gateway["client"].get(f"/v1/runs/{run['id']}/result", headers=member)
        assert result.json() == {
            "id": run["id"],
            "status": "succeeded",
            "output": {"category": "billing", "ticket_filed": True},
        }
        assert len(ex["models"].calls) == 1
    async with gateway["db"].tenant(gateway["acme"]) as conn:
        row = await conn.fetchrow("SELECT status, finished_at FROM runs")
    assert row["status"] == "succeeded" and row["finished_at"]  # recorded by the worker


async def test_an_idempotency_key_joins_a_retry_to_the_same_run(gateway, temporal):
    await published(gateway, "support-triage")
    async with stack(gateway, temporal) as ex:
        key = {"Idempotency-Key": "order-42"}
        first = await start(
            gateway, "support-triage", TRIAGE, headers={**as_role(gateway, "member"), **key}
        )
        again = await start(
            gateway, "support-triage", TRIAGE, headers={**as_role(gateway, "member"), **key}
        )
        assert first.json()["id"] == again.json()["id"]
        bob = {**as_role(gateway, "member", sub="bob"), **key}
        other = await start(gateway, "support-triage", TRIAGE, headers=bob)
        assert other.json()["id"] != first.json()["id"]  # one caller's key never joins another's
        assert len(ex["models"].calls) == 2


async def test_an_agent_with_an_unbound_connector_doesnt_start(gateway, temporal):
    """Acceptance #22: a run gets a connection only from the admin's binding."""
    await published(gateway, "support-triage", bind=False)
    async with stack(gateway, temporal) as ex:
        refused = await start(
            gateway, "support-triage", {**TRIAGE, "connections": {"helpdesk": "x"}}
        )
        assert refused.status_code == 422
        assert refused.json()["error"]["code"] in ("connection_required", "invalid_input")
        refused = await start(gateway, "support-triage", TRIAGE)
        assert refused.status_code == 422
        assert refused.json()["error"]["code"] == "connection_required"
        assert ex["models"].calls == []


async def test_bad_input_is_refused_and_nothing_is_recorded(gateway, temporal):
    await published(gateway, "support-triage")
    async with stack(gateway, temporal):
        refused = await start(gateway, "support-triage", {"message": 42})
        assert refused.status_code == 422 and refused.json()["error"]["code"] == "invalid_input"
        missing = await start(gateway, "no-such-agent", TRIAGE)
        assert missing.status_code == 404
    async with gateway["db"].tenant(gateway["acme"]) as conn:
        assert await conn.fetchval("SELECT count(*) FROM runs") == 0


async def test_a_run_reveals_nothing_to_those_who_cant_see_it(gateway, temporal):
    await published(gateway, "support-triage")
    async with stack(gateway, temporal):
        run_id = (await start(gateway, "support-triage", TRIAGE)).json()["id"]
        client = gateway["client"]

        async def code(headers):
            response = await client.get(f"/v1/runs/{run_id}", headers=headers)
            return response.status_code, response.json().get("error", {}).get("code")

        globex = as_role(gateway, "owner", sub="mallory", organization="globex")
        assert await code(globex) == (404, "execution_not_found")  # another tenant
        assert await code(as_role(gateway, "member", sub="bob")) == (404, "execution_not_found")
        assert (await code(as_role(gateway, "operator", sub="olga")))[0] == 200  # operators see all
        assert (await client.get("/v1/runs/exec_nonexistent", headers=globex)).status_code == 404


async def test_a_caller_cant_use_connector_actions_it_wasnt_granted(gateway, temporal):
    """Acceptance #24: the run's actions are the spec's and the caller's, together."""
    await published(gateway, "support-triage")
    async with stack(gateway, temporal) as ex:
        made = await gateway["client"].post(
            "/v1/api-keys",
            headers=as_role(gateway, "admin", "member"),
            json={"name": "reader", "roles": ["member"], "connector_actions": ["crm.contacts.get"]},
        )
        key = bearer(made.json()["key"])
        run = (await start(gateway, "support-triage", TRIAGE, headers=key)).json()
        assert run["status"] == "succeeded", run  # the spec's failure path took over
        result = await gateway["client"].get(f"/v1/runs/{run['id']}/result", headers=key)
        assert result.json()["output"] == {
            "category": "billing",
            "ticket_filed": False,
            "error_code": "not_authorized",
        }
        assert ex["connectors"].calls == []  # the connector was never reached


async def test_a_slow_run_answers_202_with_where_to_look(gateway, temporal):
    def slow(call):
        time.sleep(1.5)
        return {"category": "billing", "urgent": False}

    await published(gateway, "support-triage")
    async with stack(gateway, temporal, models=triage_models(slow), sync_budget=0.3):
        made = await start(gateway, "support-triage", TRIAGE)
        assert made.status_code == 202, made.text
        body = made.json()
        assert body["status"] == "running" and made.headers["Location"] == body["status_url"]
        member = as_role(gateway, "member")
        early = await gateway["client"].get(f"{body['status_url']}/result", headers=member)
        assert early.status_code == 202 and early.json()["status"] == "running"
        for _ in range(100):
            run = (await gateway["client"].get(body["status_url"], headers=member)).json()
            if run["status"] != "running":
                break
            await asyncio.sleep(0.1)
        assert run["status"] == "succeeded"


async def test_a_run_that_runs_out_of_time_says_so(gateway, temporal):
    """Acceptance #16: the deadline and the reason are on the run."""
    spec = example("support-triage")
    next(n for n in spec["workflow"]["nodes"] if n["id"] == "classify")["timeout_seconds"] = 1

    def slow(call):
        time.sleep(3)
        return {"category": "billing", "urgent": False}

    await published(gateway, "support-triage", spec=spec)
    async with stack(gateway, temporal, models=triage_models(slow)):
        run = (await start(gateway, "support-triage", TRIAGE)).json()
    assert run["status"] == "failed"
    assert run["reason"] in ("timeout", "execution_timed_out")
    assert run["deadline_at"]


# --- resume_run, cancel_run ----------------------------------------------------------------


def reminder_executors():
    return {
        "models": FakeModels({"draft": lambda c: {"subject": "Invoice", "body": "."}}),
        "connectors": FakeConnectors({"list_overdue": INVOICES, "send": {"sent": True}}),
    }


async def test_an_approval_is_decided_by_someone_who_holds_its_role(gateway, temporal):
    await published(gateway, "invoice-reminders")
    ex = reminder_executors()
    async with stack(gateway, temporal, **ex):
        run = (await start(gateway, "invoice-reminders", {"customer_id": "c_1"})).json()
        assert run["status"] == "waiting", run
        [pending] = run["pending"]
        assert "token" not in pending and pending["approver_roles"] == ["finance_manager"]
        url = f"/v1/runs/{run['id']}/approvals/{pending['instance']}"
        decision = {"decision": "approved", "payload_hash": pending["payload_hash"]}
        client = gateway["client"]

        refused = await client.post(url, headers=as_role(gateway, "operator"), json=decision)
        assert refused.status_code == 403  # an operator, but not a finance manager
        refused = await client.post(
            url, headers=as_role(gateway, "member", "finance_manager"), json=decision
        )
        assert refused.status_code == 403  # a finance manager, but not allowed to approve
        refused = await client.post(
            url,
            headers=as_role(gateway, "operator", "finance_manager"),
            json={**decision, "payload_hash": "sha256:" + "0" * 64},
        )
        assert refused.status_code == 422  # not the action that was shown
        assert ex["connectors"].calls_for("send") == []

        done = await client.post(
            url, headers=as_role(gateway, "operator", "finance_manager", sub="fin"), json=decision
        )
        assert done.status_code == 200, done.text
        assert done.json()["status"] == "succeeded"
        assert len(ex["connectors"].calls_for("send")) == 1


async def test_the_inbox_shows_each_approval_to_those_who_can_decide_it(gateway, temporal):
    await published(gateway, "invoice-reminders")
    ex = reminder_executors()
    async with stack(gateway, temporal, **ex):
        run = (await start(gateway, "invoice-reminders", {"customer_id": "c_1"})).json()
        assert run["status"] == "waiting", run
        client = gateway["client"]
        finance = as_role(gateway, "operator", "finance_manager", sub="fin")

        # Nobody has looked at the run since it paused: the index may still say running.
        async with gateway["db"].tenant(gateway["acme"]) as conn:
            await conn.execute("UPDATE runs SET status = 'running'")
        inbox = (await client.get("/v1/approvals", headers=finance)).json()["approvals"]
        [item] = inbox
        assert (item["run_id"], item["agent_id"]) == (run["id"], "invoice-reminders")
        assert item["approver_roles"] == ["finance_manager"] and "token" not in item
        assert item["payload"]["messages"] and item["payload_hash"].startswith("sha256:")
        # Not a finance manager: nothing to decide. Not allowed to approve: no inbox.
        other = as_role(gateway, "operator", "support_lead")
        assert (await client.get("/v1/approvals", headers=other)).json()["approvals"] == []
        member = as_role(gateway, "member", "finance_manager")
        assert (await client.get("/v1/approvals", headers=member)).status_code == 403

        decided = await client.post(
            f"/v1/runs/{item['run_id']}/approvals/{item['instance']}",
            headers=finance,
            json={"decision": "rejected", "payload_hash": item["payload_hash"]},
        )
        assert decided.status_code == 200, decided.text
        assert (await client.get("/v1/approvals", headers=finance)).json()["approvals"] == []
        assert ex["connectors"].calls_for("send") == []  # rejected: nothing sent


async def test_a_caller_cancels_their_run_and_others_cant(gateway, temporal):
    await published(gateway, "invoice-reminders")
    async with stack(gateway, temporal, **reminder_executors()):
        run = (await start(gateway, "invoice-reminders", {"customer_id": "c_1"})).json()
        url = f"/v1/runs/{run['id']}/cancel"
        client = gateway["client"]
        assert (
            await client.post(url, headers=as_role(gateway, "member", sub="bob"))
        ).status_code == 404
        cancelled = await client.post(url, headers=as_role(gateway, "member"))
        assert cancelled.status_code == 200, cancelled.text
        assert (cancelled.json()["status"], cancelled.json()["reason"]) == (
            "cancelled",
            "cancelled",
        )
        result = await client.get(
            f"/v1/runs/{run['id']}/result", headers=as_role(gateway, "member")
        )
        assert result.json()["status"] == "cancelled"
    async with gateway["db"].tenant(gateway["acme"]) as conn:
        assert await conn.fetchval("SELECT reason FROM runs") == "cancelled"


# --- list_runs -----------------------------------------------------------------------------


async def test_members_list_their_own_runs_and_operators_list_all(gateway, temporal):
    await published(gateway, "support-triage")
    async with stack(gateway, temporal):
        for sub in ("alice-subject", "alice-subject", "bob"):
            made = await start(
                gateway, "support-triage", TRIAGE, headers=as_role(gateway, "member", sub=sub)
            )
            assert made.status_code == 201
        client = gateway["client"]

        async def listed(headers, query=""):
            response = await client.get(f"/v1/runs{query}", headers=headers)
            assert response.status_code == 200, response.text
            return response.json()

        mine = await listed(as_role(gateway, "member"))
        assert [r["principal_id"] for r in mine["runs"]] == ["alice-subject", "alice-subject"]
        everyone = await listed(as_role(gateway, "operator", sub="olga"))
        assert len(everyone["runs"]) == 3
        assert {r["status"] for r in everyone["runs"]} == {"succeeded"}
        page = await listed(as_role(gateway, "operator", sub="olga"), "?limit=2")
        rest = await listed(
            as_role(gateway, "operator", sub="olga"), f"?limit=2&cursor={page['next']}"
        )
        ids = [r["id"] for r in page["runs"] + rest["runs"]]
        assert len(ids) == len(set(ids)) == 3 and rest["next"] is None
        none = await listed(as_role(gateway, "operator", sub="olga"), "?status=failed")
        assert none["runs"] == []
        bad = await client.get("/v1/runs?cursor=nonsense", headers=as_role(gateway, "member"))
        assert bad.status_code == 422


# --- limits per caller and per tenant (#140) ---------------------------------------------


@asynccontextmanager
async def operator_limits(gateway):
    """An operator's connection: the app may only read a tenant's limits."""
    from platform_db import Database
    from platform_db.callers import CallerLimits

    db = await Database.connect(DATABASE_URL, schema=gateway["schema"])
    try:
        yield CallerLimits(db)
    finally:
        await db.close()


async def test_a_caller_over_its_rate_gets_429_with_retry_after(gateway):
    from platform_db.callers import CallerLimits

    gateway["app"].state.callers = CallerLimits(gateway["db"], requests_per_minute=6)  # burst 1
    client, alice = gateway["client"], as_role(gateway, "admin", "member")
    assert (await client.get("/v1/whoami", headers=alice)).status_code == 200
    refused = await client.get("/v1/whoami", headers=alice)
    assert refused.status_code == 429
    assert refused.json()["error"] == {
        "code": "rate_limited",
        "message": "over 6 requests a minute",
        "retryable": True,
    }
    assert int(refused.headers["Retry-After"]) >= 1
    bob = as_role(gateway, "member", sub="bob")
    assert (await client.get("/v1/whoami", headers=bob)).status_code == 200  # his own bucket


async def test_an_api_key_has_a_bucket_of_its_own(gateway):
    from platform_db.callers import CallerLimits

    made = await gateway["client"].post(
        "/v1/api-keys",
        headers=as_role(gateway, "admin", "member"),
        json={"name": "bot", "roles": ["member"], "act_as_creator": True},
    )
    gateway["app"].state.callers = CallerLimits(gateway["db"], requests_per_minute=6)
    key = bearer(made.json()["key"])
    assert (await gateway["client"].get("/v1/whoami", headers=key)).status_code == 200
    assert (await gateway["client"].get("/v1/whoami", headers=key)).status_code == 429
    alice = as_role(gateway, "member")  # the key acts as alice, but its bucket is the key's
    assert (await gateway["client"].get("/v1/whoami", headers=alice)).status_code == 200


async def test_a_tenant_over_its_active_runs_gets_429(gateway, temporal):
    from platform_db.callers import CallerLimits

    async with operator_limits(gateway) as operator:
        await operator.set(gateway["acme"], max_active_runs=1)
    await published(gateway, "invoice-reminders")
    callers = CallerLimits(gateway["db"], requests_per_minute=None)
    async with stack(gateway, temporal, callers=callers, **reminder_executors()):
        first = await start(gateway, "invoice-reminders", {"customer_id": "c_1"})
        assert first.json()["status"] == "waiting"  # active: waiting on its approval
        second = await start(gateway, "invoice-reminders", {"customer_id": "c_2"})
        assert second.status_code == 429 and second.headers["Retry-After"]
        assert "1 active runs" in second.json()["error"]["message"]
        cancel = f"/v1/runs/{first.json()['id']}/cancel"
        assert (
            await gateway["client"].post(cancel, headers=as_role(gateway, "member"))
        ).status_code == 200
        third = await start(gateway, "invoice-reminders", {"customer_id": "c_3"})
        assert third.status_code == 201  # the cancelled run freed its slot
        await gateway["client"].post(
            f"/v1/runs/{third.json()['id']}/cancel", headers=as_role(gateway, "member")
        )


async def test_the_plan_tightens_a_runs_limits(gateway, temporal):
    from platform_db.callers import CallerLimits

    async with operator_limits(gateway) as operator:
        await operator.set(gateway["acme"], plan={"max_duration_seconds": 30})
    await published(gateway, "support-triage")  # its spec allows 120 seconds
    callers = CallerLimits(gateway["db"], requests_per_minute=None)
    async with stack(gateway, temporal, callers=callers):
        run = (await start(gateway, "support-triage", TRIAGE)).json()
    started = datetime.fromisoformat(run["started_at"])
    assert datetime.fromisoformat(run["deadline_at"]) - started == timedelta(seconds=30)
    spec = (
        await gateway["client"].get("/v1/agents/support-triage", headers=as_role(gateway, "member"))
    ).json()
    assert spec["spec"]["limits"]["max_duration_seconds"] == 120  # the published spec is unchanged


async def test_a_runs_context_carries_its_key_and_an_expiring_authorisation(gateway, temporal):
    """#26: the gateway sets when the run's authorisation must be rechecked."""
    from agent_worker.workflow import AgentRunWorkflow

    await published(gateway, "support-triage")
    made = await gateway["client"].post(
        "/v1/api-keys",
        headers=as_role(gateway, "admin", "member"),
        json={"name": "bot", "roles": ["member"]},
    )
    async with stack(gateway, temporal):
        before = time.time()
        run = (
            await start(gateway, "support-triage", TRIAGE, headers=bearer(made.json()["key"]))
        ).json()
        record = await temporal.client.get_workflow_handle(run["id"]).query(
            AgentRunWorkflow.get_record
        )
    ctx = record["context"]
    assert ctx["credential"] == made.json()["id"] and ctx["principal_kind"] == "service"
    assert before + 3590 < ctx["authorized_until"] < time.time() + 3610  # an hour


# --- releases: canaries and rollbacks (#37) ---------------------------------------------


async def publish_versions(gateway, name, *versions):
    spec = example(name)
    for v in versions:
        await published(gateway, name, spec={**spec, "version": v})
    return spec["id"]


async def release(gateway, agent_id, **body):
    return await gateway["client"].put(
        f"/v1/agents/{agent_id}/release",
        headers=as_role(gateway, "owner", "publisher"),
        json=body,
    )


async def test_a_canary_gets_its_share_and_a_retry_keeps_its_version(gateway, temporal):
    agent = await publish_versions(gateway, "support-triage", "1.0.0", "1.1.0")
    async with stack(gateway, temporal):
        set_ = await release(
            gateway, agent, stable_version="1.0.0", canary_version="1.1.0", canary_percent=50
        )
        assert set_.status_code == 200, set_.text
        versions = set()
        for i in range(16):
            run = await start(
                gateway,
                agent,
                TRIAGE,
                headers={**as_role(gateway, "member"), "Idempotency-Key": f"k-{i}"},
            )
            versions.add(run.json()["agent_version"])
        assert versions == {"1.0.0", "1.1.0"}  # both get runs

        key = {**as_role(gateway, "member"), "Idempotency-Key": "the-same-order"}
        first = (await start(gateway, agent, TRIAGE, headers=key)).json()
        for _ in range(4):  # a retry joins its run, on its version, every time
            again = (await start(gateway, agent, TRIAGE, headers=key)).json()
            assert (again["id"], again["agent_version"]) == (first["id"], first["agent_version"])

        rolled = await gateway["client"].post(
            f"/v1/agents/{agent}/release/rollback", headers=as_role(gateway, "publisher")
        )
        assert rolled.json()["canary_version"] is None
        for i in range(6):
            run = await start(
                gateway,
                agent,
                TRIAGE,
                headers={**as_role(gateway, "member"), "Idempotency-Key": f"after-{i}"},
            )
            assert run.json()["agent_version"] == "1.0.0"
        asked = await start(gateway, agent, TRIAGE, params={"version": "1.1.0"})
        assert asked.json()["agent_version"] == "1.1.0"  # still runnable, asked for by name


async def test_a_rollback_leaves_runs_in_flight_on_their_version(gateway, temporal):
    agent = await publish_versions(gateway, "invoice-reminders", "1.0.0", "1.1.0")
    ex = reminder_executors()
    async with stack(gateway, temporal, **ex):
        await release(
            gateway, agent, stable_version="1.0.0", canary_version="1.1.0", canary_percent=100
        )
        on_canary = (await start(gateway, agent, {"customer_id": "c_1"})).json()
        assert (on_canary["agent_version"], on_canary["status"]) == ("1.1.0", "waiting")

        await gateway["client"].post(
            f"/v1/agents/{agent}/release/rollback", headers=as_role(gateway, "publisher")
        )
        after = (await start(gateway, agent, {"customer_id": "c_2"})).json()
        assert after["agent_version"] == "1.0.0"

        [pending] = on_canary["pending"]
        done = await gateway["client"].post(
            f"/v1/runs/{on_canary['id']}/approvals/{pending['instance']}",
            headers=as_role(gateway, "operator", "finance_manager", sub="fin"),
            json={"decision": "approved", "payload_hash": pending["payload_hash"]},
        )
        assert done.status_code == 200, done.text
        assert (done.json()["status"], done.json()["agent_version"]) == ("succeeded", "1.1.0")
        await gateway["client"].post(
            f"/v1/runs/{after['id']}/cancel", headers=as_role(gateway, "member")
        )

        seen = (
            await gateway["client"].get(
                f"/v1/agents/{agent}/release", headers=as_role(gateway, "member")
            )
        ).json()
        assert seen["outcomes_24h"]["1.1.0"] == {"succeeded": 1}
        assert seen["outcomes_24h"]["1.0.0"] == {"cancelled": 1}


async def test_what_a_release_may_be(gateway, temporal):
    agent = await publish_versions(gateway, "support-triage", "1.0.0", "1.1.0", "2.0.0")
    async with stack(gateway, temporal):
        across = await release(
            gateway, agent, stable_version="1.0.0", canary_version="2.0.0", canary_percent=10
        )
        assert across.status_code == 422 and "major" in across.json()["error"]["message"]
        assert (
            await release(
                gateway, agent, stable_version="1.0.0", canary_version="9.9.9", canary_percent=10
            )
        ).status_code == 404
        assert (
            await release(gateway, agent, stable_version="1.0.0", canary_percent=10)
        ).status_code == 422
        member = await gateway["client"].put(
            f"/v1/agents/{agent}/release",
            headers=as_role(gateway, "member"),
            json={"stable_version": "1.0.0"},
        )
        assert member.status_code == 403

        nothing = await gateway["client"].post(
            f"/v1/agents/{agent}/release/promote", headers=as_role(gateway, "publisher")
        )
        assert nothing.status_code == 422  # no release, no canary
        default = (
            await gateway["client"].get(
                f"/v1/agents/{agent}/release", headers=as_role(gateway, "member")
            )
        ).json()
        assert (default["stable_version"], default["pinned"]) == ("2.0.0", False)  # the latest

        await release(
            gateway, agent, stable_version="1.0.0", canary_version="1.1.0", canary_percent=5
        )
        promoted = await gateway["client"].post(
            f"/v1/agents/{agent}/release/promote", headers=as_role(gateway, "publisher")
        )
        body = promoted.json()
        assert (body["stable_version"], body["canary_version"], body["canary_percent"]) == (
            "1.1.0",
            None,
            0,
        )
        run = await start(gateway, agent, TRIAGE)
        assert run.json()["agent_version"] == "1.1.0"  # pinned: not the latest (2.0.0)
