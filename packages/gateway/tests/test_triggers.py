"""Triggers (ADR 0018, #241): a declared trigger, turned on by a person, fires through
its Temporal Schedule; the firing rechecks the owner, admits the run as them through
the gateway's own admission, waits for it and records how it went. Failures pause it.

Temporal's time-skipping test server has no Schedules: these use a local dev server, and
fire a schedule now (`trigger()`) rather than wait for its cron."""

import asyncio
import copy
import time
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio

from .test_runs import (
    as_role,
    bearer,
    connection,
    example,
    triage_models,
)

NIGHTLY = {
    "schedule": {"cron": "0 9 * * 1-5", "timezone": "Asia/Kolkata"},
    "input": {
        "message": {"ref": "trigger.scheduled_at"},
        "customer_email": {"const": "ops@example.com"},
    },
}


@pytest_asyncio.fixture(scope="module")
async def env():
    from temporalio.common import SearchAttributeKey
    from temporalio.testing import WorkflowEnvironment

    async with await WorkflowEnvironment.start_local(
        search_attributes=[SearchAttributeKey.for_keyword("AgentTenantId")]
    ) as environment:
        yield environment


def owner(gateway, sub="olga", *roles):
    return as_role(gateway, *(roles or ("operator", "member")), sub=sub)


async def publish(gateway, version="1.0.0", triggers=None):
    spec = copy.deepcopy(example("support-triage"))
    spec["version"] = version
    spec["triggers"] = {"nightly": NIGHTLY} if triggers is None else triggers
    client, publisher = gateway["client"], as_role(gateway, "owner", "admin")
    made = await client.post("/v1/agents", headers=publisher, json={"spec": spec})
    assert made.status_code == 201, made.text
    bindings = {
        n: await connection(gateway, use["connector_id"])
        for n, use in spec["connectors"].items()
        if use["connector_id"] != "platform"
    }
    await client.put("/v1/agents/support-triage/bindings", headers=publisher,
                     json={"bindings": bindings})  # fmt: skip
    return spec


@asynccontextmanager
async def triggers(gateway, env, models=None, connectors=None):
    """The gateway's runs and triggers on the dev server, a run worker, and a triggers
    worker; yields the store and the connectors' fake (to see what ran)."""
    from agent_engine import FakeConnectors
    from agent_gateway.runs import Runs
    from agent_gateway.trigger_worker import build
    from agent_gateway.triggers import Triggers
    from agent_worker import build_worker
    from agent_worker.authorization import Reauthorizer
    from platform_db.callers import CallerLimits
    from platform_db.runs import RunIndex
    from platform_db.triggers import TriggerStore

    queue = f"q-{uuid.uuid4().hex[:8]}"
    db, index, store = gateway["db"], RunIndex(gateway["db"]), TriggerStore(gateway["db"])
    runs = Runs(gateway["app"].state.registry, env.client, index, task_queue=queue,
                sync_budget=3.0, callers=CallerLimits(db, requests_per_minute=None))  # fmt: skip
    gateway["app"].state.runs = runs
    gateway["app"].state.triggers = Triggers(gateway["app"].state.registry, env.client, store)
    connectors = connectors or FakeConnectors({"file_ticket": {"ticket_id": "T-1"}})
    async with (
        build_worker(env.client, task_queue=queue, runs=index, max_cached_workflows=0,
                     models=models or triage_models(), connectors=connectors),
        build(env.client, store, runs, index, Reauthorizer(db)),
    ):  # fmt: skip
        yield store, connectors
    for row in await store.list(gateway["acme"]):  # schedules outlive the test otherwise
        await gateway["app"].state.triggers.delete(_admin(gateway), row.agent_id, row.name)


def _admin(gateway):
    from agent_gateway.identity import Identity

    return Identity(gateway["acme"], "admin-subject", "user", frozenset({"admin", "member"}),
                    "oidc")  # fmt: skip


async def fired(gateway, store, *, count=1, timeout=30.0):
    """Wait until the trigger's newest `count` firings have finished."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        firings = await store.firings(gateway["acme"], "support-triage", "nightly", 20)
        done = [f for f in firings if f["outcome"] != "started"]
        if len(done) >= count:
            return firings
        await asyncio.sleep(0.3)
    pytest.fail(f"no finished firing in {timeout}s: {firings}")


async def test_a_turned_on_trigger_fires_a_run_as_its_owner(gateway, env):
    await publish(gateway)
    client = gateway["client"]
    async with triggers(gateway, env) as (store, connectors):
        await client.get("/v1/whoami", headers=owner(gateway))  # olga, a member
        on = await client.post("/v1/agents/support-triage/triggers/nightly/enable",
                               headers=owner(gateway))  # fmt: skip
        assert on.status_code == 200, on.text
        view = on.json()
        assert view["state"] == "on" and view["owner"] == "olga" and view["version"] == "1.0.0"
        assert len(view["next_firings"]) == 5
        lapses = datetime.fromisoformat(view["authorized_until"]) - datetime.now(UTC)
        assert timedelta(days=29) < lapses <= timedelta(days=30)
        from agent_gateway.triggers import schedule_id

        handle = env.client.get_schedule_handle(
            schedule_id(gateway["acme"], "support-triage", "nightly")
        )
        described = await handle.describe()
        assert described.schedule.spec.time_zone_name == "Asia/Kolkata"
        for at in view["next_firings"]:  # 09:00 in Kolkata is 03:30 UTC, on weekdays
            when = datetime.fromisoformat(at)
            assert (when.hour, when.minute) == (3, 30) and when.weekday() < 5
        await handle.trigger()  # fire it now, as its cron would
        [firing] = await fired(gateway, store)
        assert firing["outcome"] == "succeeded" and firing["run_id"]
        run = (await client.get(f"/v1/runs/{firing['run_id']}", headers=owner(gateway))).json()
        assert run["status"] == "succeeded" and run["principal_id"] == "olga"
        assert run["channel"] == "trigger"
        assert len(connectors.calls_for("file_ticket")) == 1  # the run did its work
        listed = (await client.get("/v1/triggers", headers=owner(gateway))).json()["triggers"]
        assert [t["name"] for t in listed] == ["nightly"] and listed[0]["firings"]
        bob = owner(gateway, "bob", "member")
        theirs = await client.get("/v1/triggers", headers=bob)
        assert theirs.json()["triggers"] == []  # another member sees only their own
        path = "/v1/agents/support-triage/triggers/nightly"
        for touched in (
            client.get(path, headers=bob),
            client.post(f"{path}/pause", headers=bob),
            client.post(f"{path}/fire", headers=bob),
            client.delete(path, headers=bob),
        ):
            assert (await touched).status_code == 404  # not theirs: as if it weren't there
        assert (await store.get(gateway["acme"], "support-triage", "nightly")).state == "on"


async def test_a_firing_starts_one_run_however_often_it_is_retried(gateway, env):
    from agent_gateway.trigger_worker import Fire
    from agent_gateway.triggers import FiringRef

    await publish(gateway)
    async with triggers(gateway, env) as (store, _):
        await gateway["client"].get("/v1/whoami", headers=owner(gateway))
        await gateway["client"].post("/v1/agents/support-triage/triggers/nightly/enable",
                                     headers=owner(gateway))  # fmt: skip
        from agent_gateway.trigger_worker import TriggerActivities
        from agent_worker.authorization import Reauthorizer
        from platform_db.runs import RunIndex

        acts = TriggerActivities(store, gateway["app"].state.runs, RunIndex(gateway["db"]),
                                 Reauthorizer(gateway["db"]))  # fmt: skip
        req = Fire(FiringRef(gateway["acme"], "support-triage", "nightly"),
                   "2026-11-25T03:30:00+00:00")  # fmt: skip
        first, again = await acts.fire(req), await acts.fire(req)
        assert first.outcome == "started" and again.run_id == first.run_id
        assert first.firing_key == "trigger:support-triage/nightly:2026-11-25T03:30:00Z"


async def test_who_may_turn_a_trigger_on(gateway, env):
    await publish(gateway)
    client = gateway["client"]
    async with triggers(gateway, env):
        member = await client.post("/v1/agents/support-triage/triggers/nightly/enable",
                                   headers=owner(gateway, "bob", "member"))  # fmt: skip
        assert member.status_code == 403  # may run it, but not make it run itself
        creator = as_role(gateway, "admin", "operator", "member")  # a key holds its creator's
        made = await client.post("/v1/api-keys", headers=creator,
                                 json={"name": "bot", "roles": ["operator", "member"]})  # fmt: skip
        assert made.status_code == 201, made.text
        key = await client.post("/v1/agents/support-triage/triggers/nightly/enable",
                                headers=bearer(made.json()["key"]))  # fmt: skip
        assert key.status_code == 422 and "a person" in key.json()["error"]["message"]
        absent = await client.post("/v1/agents/support-triage/triggers/hourly/enable",
                                   headers=owner(gateway))  # fmt: skip
        assert absent.status_code == 422 and "declares no trigger" in absent.text


async def test_a_lapsed_authorization_or_a_removed_owner_pauses_it(gateway, env):
    from agent_gateway.triggers import schedule_id

    await publish(gateway)
    client = gateway["client"]
    async with triggers(gateway, env) as (store, _):
        await client.get("/v1/whoami", headers=owner(gateway))
        await client.post("/v1/agents/support-triage/triggers/nightly/enable",
                          headers=owner(gateway))  # fmt: skip
        async with gateway["db"].tenant(gateway["acme"]) as conn:
            await conn.execute("UPDATE triggers SET authorized_until = now() - interval '1 s'")
        handle = env.client.get_schedule_handle(
            schedule_id(gateway["acme"], "support-triage", "nightly")
        )
        await handle.trigger()
        [firing] = await fired(gateway, store)
        assert firing["outcome"] == "refused" and "authorization lapsed" in firing["reason"]
        row = await store.get(gateway["acme"], "support-triage", "nightly")
        assert row.state == "paused" and "authorization lapsed" in row.paused_reason
        assert (await handle.describe()).schedule.state.paused
        resumed = await client.post("/v1/agents/support-triage/triggers/nightly/resume",
                                    headers=owner(gateway))  # fmt: skip
        assert resumed.json()["state"] == "on"  # its owner resuming renews it
        assert not (await handle.describe()).schedule.state.paused
        removed = await client.delete(
            "/v1/members/olga", headers=as_role(gateway, "admin", "member")
        )
        assert removed.status_code in (200, 204), removed.text
        await asyncio.sleep(1.1)  # a new second: a new scheduled time, so a new firing
        await handle.trigger()
        firings = await fired(gateway, store, count=2)
        assert firings[0]["outcome"] == "refused" and "owner can't run it" in firings[0]["reason"]
        assert (await store.get(gateway["acme"], "support-triage", "nightly")).state == "paused"


async def test_three_failed_runs_in_a_row_pause_it(gateway, env):
    from agent_engine import FakeModels
    from agent_gateway.triggers import schedule_id

    await publish(gateway)
    client = gateway["client"]
    broken = FakeModels({"classify": {"wrong": "shape"}})  # fails the node's schema
    async with triggers(gateway, env, models=broken) as (store, _):
        await client.get("/v1/whoami", headers=owner(gateway))
        await client.post("/v1/agents/support-triage/triggers/nightly/enable",
                          headers=owner(gateway))  # fmt: skip
        handle = env.client.get_schedule_handle(
            schedule_id(gateway["acme"], "support-triage", "nightly")
        )
        for count in (1, 2, 3):
            await handle.trigger()
            await fired(gateway, store, count=count)
            await asyncio.sleep(1.1)  # a new second: a new scheduled time, a new firing
        row = await store.get(gateway["acme"], "support-triage", "nightly")
        assert row.state == "paused" and "3 runs in a row failed" in row.paused_reason


async def test_triggers_follow_the_stable_release(gateway, env):
    await publish(gateway, "1.0.0")
    client = gateway["client"]
    publisher = as_role(gateway, "owner", "admin")
    async with triggers(gateway, env) as (store, _):
        await client.get("/v1/whoami", headers=owner(gateway))
        await client.post("/v1/agents/support-triage/triggers/nightly/enable",
                          headers=owner(gateway))  # fmt: skip
        hourly = {**NIGHTLY, "schedule": {"cron": "0 * * * *"}}
        await publish(gateway, "1.0.1", triggers={"nightly": hourly})
        await client.put("/v1/agents/support-triage/release", headers=publisher,
                         json={"stable_version": "1.0.1"})  # fmt: skip
        row = await store.get(gateway["acme"], "support-triage", "nightly")
        assert row.state == "on" and row.version == "1.0.1"
        assert row.config["schedule"]["cron"] == "0 * * * *"
        await publish(gateway, "1.0.2", triggers={})
        await client.put("/v1/agents/support-triage/release", headers=publisher,
                         json={"stable_version": "1.0.2"})  # fmt: skip
        row = await store.get(gateway["acme"], "support-triage", "nightly")
        assert row.state == "paused" and "doesn't declare 'nightly'" in row.paused_reason


def test_a_firing_maps_constants_and_what_it_provides():
    from agent_gateway.triggers import firing_key, mapped_input

    config = {"input": {
        "message": {"ref": "trigger.message.subject"}, "region": {"const": "south"},
        "since": {"ref": "trigger.previous_at"}, "missing": {"ref": "trigger.message.labels"},
    }}  # fmt: skip
    provided = {"message": {"subject": "Refund"}, "previous_at": None}
    assert mapped_input(config, provided) == {
        "message": "Refund", "region": "south", "since": None, "missing": None,
    }  # fmt: skip
    from datetime import UTC, datetime, timedelta, timezone

    at = datetime(2026, 11, 25, 9, 0, tzinfo=timezone(timedelta(hours=5, minutes=30)))
    assert firing_key("digest", "nightly", at) == "trigger:digest/nightly:2026-11-25T03:30:00Z"
    assert firing_key("digest", "nightly", at.astimezone(UTC)) == firing_key(
        "digest", "nightly", at
    )


def test_a_firing_notices_its_run_ending_promptly():
    """A firing holds the schedule's overlap until its run ends: it must look often early
    on, or `skip` drops the next firing after a quick run (found live, every minute)."""
    from agent_gateway.trigger_worker import check_every

    elapsed, looked = 0.0, 0
    while elapsed < 60:  # a minute's schedule: a quick run is seen ending in a second
        elapsed += check_every(elapsed)
        looked += 1
    assert check_every(0) == 1.0 and check_every(299) == 5.0
    assert check_every(3599) == 30.0 and check_every(86_400) == 300.0
    assert looked <= 40  # ...without looking more than needed
