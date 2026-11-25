"""Dedicated worker pools (ADR 0017 §4, #223): a tenant given a pool has its runs
admitted to that pool's queue. They never run on shared workers; while the pool is down
they wait, and run once it's back. Tenants without a pool are unaffected."""

import asyncio
import time
import uuid

import pytest
import pytest_asyncio

from agent_engine import FakeConnectors

from .test_runs import (
    TRIAGE,
    as_role,
    connection,
    operator_limits,
    published,
    start,
    triage_models,
)


@pytest_asyncio.fixture(scope="module")
async def env():
    """Its own real-time dev server: a run left waiting for its pool would otherwise
    hold the shared time-skipping server's clock for later tests."""
    from temporalio.common import SearchAttributeKey
    from temporalio.testing import WorkflowEnvironment

    async with await WorkflowEnvironment.start_local(
        search_attributes=[SearchAttributeKey.for_keyword("AgentTenantId")]
    ) as environment:
        yield environment


def runs_on(gateway, env, queue):
    from agent_gateway.runs import Runs
    from platform_db.callers import CallerLimits
    from platform_db.runs import RunIndex

    index = RunIndex(gateway["db"])
    gateway["app"].state.runs = Runs(
        gateway["app"].state.registry,
        env.client,
        index,
        task_queue=queue,
        sync_budget=3.0,
        callers=CallerLimits(gateway["db"], requests_per_minute=None),
    )
    return index


class Workers:
    """Each queue's workers, and the connector steps each of them ran."""

    def __init__(self, env, index):
        self.env, self.index, self.connectors = env, index, {}

    def on(self, queue):
        from agent_worker import build_worker

        connectors = self.connectors.setdefault(
            queue, FakeConnectors({"file_ticket": {"ticket_id": "T-1"}})
        )
        return build_worker(
            self.env.client, task_queue=queue, runs=self.index, max_cached_workflows=0,
            models=triage_models(), connectors=connectors,
        )  # fmt: skip

    def ran(self):
        return {q: len(c.calls) for q, c in self.connectors.items() if c.calls}


async def status(gateway, run_id, headers):
    answer = await gateway["client"].get(f"/v1/runs/{run_id}", headers=headers)
    return answer.status_code, answer.json()


async def test_a_dedicated_tenants_runs_wait_for_its_pool_and_never_run_elsewhere(gateway, env):
    from temporalio.api.enums.v1 import EventType

    queue = f"q-{uuid.uuid4().hex[:8]}"
    async with operator_limits(gateway) as operator:
        await operator.set_pool(gateway["acme"], "acme")
    await published(gateway, "support-triage")
    globex_owner = as_role(gateway, "owner", "admin", organization="globex")
    globex = as_role(gateway, "member", organization="globex")
    member = as_role(gateway, "member")
    spec = (await gateway["client"].get("/v1/agents/support-triage", headers=member)).json()
    spec = spec["spec"]
    made = await gateway["client"].post("/v1/agents", headers=globex_owner, json={"spec": spec})
    assert made.status_code == 201, made.text
    bindings = {
        n: await connection(gateway, use["connector_id"], gateway["globex"])
        for n, use in spec["connectors"].items()
        if use["connector_id"] != "platform"
    }
    bound = await gateway["client"].put(
        "/v1/agents/support-triage/bindings", headers=globex_owner, json={"bindings": bindings}
    )
    assert bound.status_code == 200, bound.text
    workers = Workers(env, runs_on(gateway, env, queue))

    async with workers.on(queue):  # shared workers only: the pool is down
        dedicated = await start(gateway, "support-triage", TRIAGE)
        assert dedicated.status_code == 202  # started, and waiting for its pool
        run_id = dedicated.json()["id"]
        handle = env.client.get_workflow_handle(run_id)
        assert (await handle.describe()).task_queue == f"{queue}.acme"
        shared = await start(gateway, "support-triage", TRIAGE, headers=globex)
        assert shared.status_code == 201 and shared.json()["status"] == "succeeded"
        assert workers.ran() == {queue: 1}  # globex's step, on a shared worker
        await asyncio.sleep(2)  # the shared worker had every chance to take acme's run
        events = [e.event_type async for e in handle.fetch_history_events()]
        assert EventType.EVENT_TYPE_WORKFLOW_TASK_STARTED not in events  # nobody ran it
        code, waiting = await status(gateway, run_id, as_role(gateway, "member"))
        assert code == 200 and waiting["status"] == "running"  # read from the database (#239)
        started = time.monotonic()
        listed = await gateway["client"].get("/v1/runs", headers=as_role(gateway, "member"))
        assert listed.status_code == 200 and time.monotonic() - started < 3  # nobody asked
        assert run_id in [r["id"] for r in listed.json()["runs"]]

    async with workers.on(queue + ".acme"):  # the pool comes back
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            code, run = await status(gateway, run_id, as_role(gateway, "member"))
            if code == 200 and run["status"] == "succeeded":
                break
            await asyncio.sleep(0.5)
        else:
            pytest.fail(f"the run didn't finish on its pool: {code} {run}")
    assert workers.ran() == {queue: 1, queue + ".acme": 1}  # acme's step, on its own pool

    async with operator_limits(gateway) as operator:  # back to shared workers
        await operator.set_pool(gateway["acme"], None)
    async with workers.on(queue):
        again = await start(gateway, "support-triage", TRIAGE)
        assert again.status_code == 201 and again.json()["status"] == "succeeded"
    assert workers.ran() == {queue: 2, queue + ".acme": 1}


async def test_a_pool_name_is_a_dns_label(gateway):
    async with operator_limits(gateway) as operator:
        for bad in ("", "Acme", "acme_pool", "-acme", "a" * 33, "acme.eu"):
            with pytest.raises(ValueError, match="not a pool name"):
                await operator.set_pool(gateway["acme"], bad)
        await operator.set_pool(gateway["acme"], "eu-1")
        assert (await operator.limits(gateway["acme"])).worker_pool == "eu-1"
        await operator.set_pool(gateway["acme"], None)
        assert (await operator.limits(gateway["acme"])).worker_pool is None


async def test_the_app_cant_move_a_tenant_onto_a_pool(gateway):
    """Pools are infrastructure: an operator assigns them; the app only reads."""
    import asyncpg

    from platform_db.callers import CallerLimits

    with pytest.raises(asyncpg.InsufficientPrivilegeError):
        await CallerLimits(gateway["db"]).set_pool(gateway["acme"], "acme")


async def test_the_database_refuses_a_bad_pool_name_too(gateway):
    """An operator writing SQL directly still can't name a pool that isn't a DNS label."""
    import asyncpg

    async with (
        operator_limits(gateway) as operator,
        operator.db.tenant(gateway["acme"]) as conn,
    ):
        with pytest.raises(asyncpg.CheckViolationError):
            await conn.execute(
                "INSERT INTO tenant_limits (tenant_id, worker_pool) VALUES (app_tenant(), $1)"
                " ON CONFLICT (tenant_id) DO UPDATE SET worker_pool = $1",
                "Acme EU",
            )
