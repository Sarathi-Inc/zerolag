"""Unpublishing an agent (#276): nothing new starts on it through any channel, its
triggers stop, runs already going finish (or are cancelled, if asked), and the same spec
published again brings it back."""

import copy
import os

import pytest
import pytest_asyncio

from .conftest import A2A_AUDIENCE, MCP_AUDIENCE, bearer, mcp_client, serve_a2a, serve_mcp
from .test_registry import as_role, example, publish
from .test_runs import published, reminder_executors, stack, start, temporal
from .test_triggers import env, owner, triggers
from .test_triggers import publish as publish_with_trigger

__all__ = ["env", "temporal"]

DATABASE_URL = os.environ.get("AGENT_BUILDER_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="set AGENT_BUILDER_DATABASE_URL")


async def unpublish(gateway, agent_id, *roles, **params):
    return await gateway["client"].delete(
        f"/v1/agents/{agent_id}", headers=as_role(gateway, *(roles or ("publisher",))),
        params=params,
    )  # fmt: skip


# --- the registry ----------------------------------------------------------------------------


@pytest.mark.parametrize("roles", [("member",), ("operator",)])
async def test_only_owners_admins_and_publishers_unpublish(gateway, roles):
    assert (await publish(gateway, example("support-triage.yaml"))).status_code == 201
    refused = await unpublish(gateway, "support-triage", *roles)
    assert refused.status_code == 403
    member = as_role(gateway, "member")
    seen = await gateway["client"].get("/v1/agents/support-triage", headers=member)
    assert seen.status_code == 200


@pytest.mark.parametrize("roles", [("owner",), ("admin",), ("publisher",)])
async def test_an_unpublished_agent_is_gone_from_the_registry(gateway, roles):
    first = example("support-triage.yaml")
    assert (await publish(gateway, first)).status_code == 201
    newer = {**copy.deepcopy(first), "version": "1.1.0"}
    assert (await publish(gateway, newer)).status_code == 201
    done = await unpublish(gateway, "support-triage", *roles)
    assert done.status_code == 200, done.text
    body = done.json()
    assert body["status"] == "unpublished" and body["versions"] == ["1.1.0", "1.0.0"]
    member = as_role(gateway, "member")
    client = gateway["client"]
    assert (await client.get("/v1/agents/support-triage", headers=member)).status_code == 404
    old = await client.get("/v1/agents/support-triage?version=1.0.0", headers=member)
    assert old.status_code == 404  # every version, not just the latest
    listed = (await client.get("/v1/agents", headers=member)).json()["agents"]
    assert [a["agent_id"] for a in listed] == []
    assert (await unpublish(gateway, "support-triage")).status_code == 404  # once
    async with gateway["db"].tenant(gateway["acme"]) as conn:  # kept, for audit
        assert await conn.fetchval("SELECT count(*) FROM agents WHERE status = 'retired'") == 2


async def test_the_same_spec_brings_it_back_and_a_changed_one_needs_a_new_version(gateway):
    spec = example("support-triage.yaml")
    assert (await publish(gateway, spec)).status_code == 201
    assert (await unpublish(gateway, "support-triage")).status_code == 200
    back = await publish(gateway, spec)
    assert back.status_code == 201, back.text
    assert back.json()["version"] == "1.0.0"
    member = as_role(gateway, "member")
    served = await gateway["client"].get("/v1/agents/support-triage", headers=member)
    assert served.status_code == 200
    assert (await publish(gateway, spec)).status_code == 409  # published again: once

    assert (await unpublish(gateway, "support-triage")).status_code == 200
    changed = copy.deepcopy(spec)
    changed["metadata"]["description"] = "Something else."
    assert (await publish(gateway, changed)).status_code == 409  # a version never changes
    assert (await publish(gateway, {**changed, "version": "2.0.0"})).status_code == 201


async def test_its_release_pin_goes_so_a_new_version_isnt_stuck_on_a_retired_one(gateway):
    spec = example("support-triage.yaml")
    assert (await publish(gateway, spec)).status_code == 201
    pinned = await gateway["client"].put(
        "/v1/agents/support-triage/release", headers=as_role(gateway, "publisher"),
        json={"stable_version": "1.0.0"},
    )  # fmt: skip
    assert pinned.status_code == 200, pinned.text
    assert (await unpublish(gateway, "support-triage")).status_code == 200
    later = {**copy.deepcopy(spec), "version": "1.2.0"}
    assert (await publish(gateway, later)).status_code == 201
    release = await gateway["client"].get(
        "/v1/agents/support-triage/release", headers=as_role(gateway, "member"))  # fmt: skip
    assert release.json()["stable_version"] == "1.2.0" and release.json()["pinned"] is False


# --- MCP and A2A -----------------------------------------------------------------------------


@pytest_asyncio.fixture
async def mcp_gateway(gateway):
    async with serve_mcp(gateway) as served:
        yield served


async def test_it_leaves_mcp_tools(mcp_gateway):
    for name in ("support-triage.yaml", "notes-search.yaml"):
        assert (await publish(mcp_gateway, example(name))).status_code == 201
    credential = mcp_gateway["issuer"].token(aud=MCP_AUDIENCE, realm_access={"roles": ["member"]})
    async with mcp_client(mcp_gateway["app"], credential) as client:
        before = [t.name for t in (await client.list_tools()).tools]
    assert "support-triage" in before
    assert (await unpublish(mcp_gateway, "support-triage")).status_code == 200
    async with mcp_client(mcp_gateway["app"], credential) as client:
        after = [t.name for t in (await client.list_tools()).tools]
    assert "support-triage" not in after and "notes-search" in after


async def test_its_a2a_card_is_gone(gateway):
    a2a = serve_a2a(gateway)
    try:
        assert (await publish(a2a, example("support-triage.yaml"))).status_code == 201
        credential = a2a["issuer"].token(aud=A2A_AUDIENCE, realm_access={"roles": ["member"]})
        url = "/a2a/agents/support-triage/.well-known/agent-card.json"
        assert (await a2a["client"].get(url, headers=bearer(credential))).status_code == 200
        assert (await unpublish(a2a, "support-triage")).status_code == 200
        assert (await a2a["client"].get(url, headers=bearer(credential))).status_code == 404
    finally:
        await a2a["client"].aclose()


# --- runs ------------------------------------------------------------------------------------


async def test_new_runs_are_refused_and_one_already_waiting_finishes(gateway, temporal):
    await published(gateway, "invoice-reminders")
    ex = reminder_executors()
    async with stack(gateway, temporal, **ex):
        run = (await start(gateway, "invoice-reminders", {"customer_id": "c_1"})).json()
        assert run["status"] == "waiting", run
        done = await unpublish(gateway, "invoice-reminders", "owner")
        assert done.status_code == 200, done.text
        assert (done.json()["runs_in_flight"], done.json()["runs_cancelled"]) == (1, 0)

        refused = await start(gateway, "invoice-reminders", {"customer_id": "c_2"})
        assert refused.status_code == 404

        [pending] = run["pending"]  # the run already going still finishes, on its version
        decided = await gateway["client"].post(
            f"/v1/runs/{run['id']}/approvals/{pending['instance']}",
            headers=as_role(gateway, "operator", "finance_manager", sub="fin"),
            json={"decision": "approved", "payload_hash": pending["payload_hash"]},
        )  # fmt: skip
        assert decided.status_code == 200, decided.text
        assert decided.json()["status"] == "succeeded"
        assert len(ex["connectors"].calls_for("send")) == 1


async def test_runs_going_are_cancelled_if_asked_by_one_who_may_cancel(gateway, temporal):
    await published(gateway, "invoice-reminders")
    async with stack(gateway, temporal, **reminder_executors()):
        run = (await start(gateway, "invoice-reminders", {"customer_id": "c_1"})).json()
        refused = await unpublish(gateway, "invoice-reminders", "admin", cancel_runs="true")
        assert refused.status_code == 403  # an admin can't cancel others' runs...
        member = as_role(gateway, "member")
        still = await gateway["client"].get("/v1/agents/invoice-reminders", headers=member)
        assert still.status_code == 200  # ...so nothing was unpublished either

        done = await unpublish(gateway, "invoice-reminders", "owner", cancel_runs="true")
        assert done.status_code == 200, done.text
        assert (done.json()["runs_in_flight"], done.json()["runs_cancelled"]) == (0, 1)
        seen = await gateway["client"].get(f"/v1/runs/{run['id']}", headers=member)
        assert seen.json()["status"] == "cancelled"  # its run stays readable


# --- triggers --------------------------------------------------------------------------------


async def test_its_triggers_pause_and_their_schedules_go(gateway, env):
    from temporalio.service import RPCError

    from agent_gateway.triggers import schedule_id

    await publish_with_trigger(gateway)
    async with triggers(gateway, env) as (store, _):
        client = gateway["client"]
        await client.get("/v1/whoami", headers=owner(gateway))
        on = await client.post("/v1/agents/support-triage/triggers/nightly/enable",
                               headers=owner(gateway))  # fmt: skip
        assert on.status_code == 200, on.text
        done = await unpublish(gateway, "support-triage", "owner")
        assert done.status_code == 200, done.text
        assert done.json()["triggers_paused"] == 1
        row = await store.get(gateway["acme"], "support-triage", "nightly")
        assert row.state == "paused" and "unpublished" in row.paused_reason
        with pytest.raises(RPCError):
            await env.client.get_schedule_handle(
                schedule_id(gateway["acme"], "support-triage", "nightly")).describe()  # fmt: skip
        resumed = await client.post("/v1/agents/support-triage/triggers/nightly/resume",
                                    headers=owner(gateway))  # fmt: skip
        assert resumed.status_code == 404  # nothing to fire until it's published again
        gone = await client.delete("/v1/agents/support-triage/triggers/nightly",
                                   headers=owner(gateway))  # fmt: skip
        assert gone.status_code == 204  # its schedule's already gone: deleting it still works
