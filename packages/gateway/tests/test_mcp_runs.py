"""Long runs over MCP (ADR 0015 §4-5, #190): the run tools and the Tasks extension.

Real Postgres, a real Temporal test server and worker, the gateway; the run tools through
the SDK's client, the Tasks extension as raw 2026-07-28 requests (so the test controls
exactly what the client declares). Only model and connector calls are fakes.
"""

import asyncio
import time

import pytest

from agent_gateway.mcp_runs import TASKS

from .conftest import MCP_AUDIENCE, mcp_client, serve_mcp
from .test_mcp import headers
from .test_runs import TRIAGE, published, reminder_executors, stack, temporal, triage_models

__all__ = ["temporal"]


def token(gw, *roles, **claims):
    return gw["issuer"].token(
        aud=MCP_AUDIENCE, realm_access={"roles": list(roles or ("member",))}, **claims
    )


def slow_models(seconds=1.5):
    def slow(call):
        time.sleep(seconds)
        return {"category": "billing", "urgent": False}

    return triage_models(slow)


async def tool(gw, name, arguments, credential=None):
    async with mcp_client(gw["app"], credential or token(gw)) as client:
        await client.list_tools()
        return await client.call_tool(name, arguments)


async def rpc(gw, method, params, *, credential=None, tasks=True, name=None):
    """One 2026-07-28 request, declaring the Tasks extension or not."""
    capabilities = {"extensions": {TASKS: {}}} if tasks else {}
    meta = {
        "io.modelcontextprotocol/protocolVersion": "2026-07-28",
        "io.modelcontextprotocol/clientCapabilities": capabilities,
    }
    h = headers(credential or token(gw), method=method)
    if name:
        h["Mcp-Name"] = name
    answered = await gw["client"].post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 7, "method": method, "params": {"_meta": meta, **params}},
        headers=h,
    )
    assert answered.status_code in (200, 400), answered.text
    return answered.json()


async def until_done(gw, task_id, credential=None, seconds=20):
    for _ in range(seconds * 10):
        task = (await rpc(gw, "tasks/get", {"taskId": task_id}, credential=credential))["result"]
        if task["status"] != "working":
            return task
        await asyncio.sleep(0.1)
    raise AssertionError(f"task {task_id} still working")


# --- the run tools ------------------------------------------------------------------------


async def test_a_handle_is_followed_with_the_run_tools(gateway, temporal):
    await published(gateway, "support-triage")
    async with stack(gateway, temporal, models=slow_models()), serve_mcp(gateway) as gw:
        gw["adapter"].sync_seconds = 0.2
        run = (await tool(gw, "support-triage", TRIAGE)).structured_content["run"]
        early = (await tool(gw, "runs.result", {"run": run})).structured_content
        assert early["status"] == "running" and early["check_with"] == "runs.result"
        for _ in range(100):
            got = (await tool(gw, "runs.get", {"run": run})).structured_content
            if got["status"] != "running":
                break
            await asyncio.sleep(0.1)
        assert got["status"] == "succeeded" and got["agent"] == "support-triage"
        assert got["result_with"] == "runs.result" and "waiting_on" not in got
        done = (await tool(gw, "runs.result", {"run": run})).structured_content
        assert done == {"run": run, "status": "succeeded",
                        "output": {"category": "billing", "ticket_filed": False}}  # fmt: skip


async def test_a_handle_grants_nothing_to_anyone_else(gateway, temporal):
    await published(gateway, "support-triage")
    async with stack(gateway, temporal), serve_mcp(gateway) as gw:
        run = (await tool(gw, "support-triage", TRIAGE)).structured_content["run"]
        for credential in (
            token(gw, sub="bob"),  # a member, but not theirs
            token(gw, organization=["globex"], sub="eve"),  # another tenant
        ):
            for name in ("runs.get", "runs.result", "runs.cancel"):
                answer = await tool(gw, name, {"run": run}, credential=credential)
                assert answer.is_error is True, name
                assert answer.structured_content["error"]["code"] == "not_found"
        # Someone who may see all runs, in the tenant, may.
        operator = await tool(
            gw, "runs.get", {"run": run}, credential=token(gw, "operator", sub="op")
        )
        assert operator.structured_content["status"] == "succeeded"


async def test_a_waiting_run_is_cancelled_and_its_action_never_happens(gateway, temporal):
    await published(gateway, "invoice-reminders")
    ex = reminder_executors()
    async with stack(gateway, temporal, **ex), serve_mcp(gateway) as gw:
        run = (await tool(gw, "invoice-reminders", {"customer_id": "c_1"})).structured_content
        assert run["status"] == "waiting"
        got = (await tool(gw, "runs.get", {"run": run["run"]})).structured_content
        assert got["waiting_on"] == "a finance_manager to approve it in the approvals inbox"
        cancelled = (await tool(gw, "runs.cancel", {"run": run["run"]})).structured_content
        assert cancelled["status"] == "cancelled"
        again = (await tool(gw, "runs.cancel", {"run": run["run"]})).structured_content
        assert again["status"] == "cancelled"  # cancelling an ended run changes nothing
        result = await tool(gw, "runs.result", {"run": run["run"]})
        assert result.is_error is True and result.structured_content["status"] == "cancelled"
        assert ex["connectors"].calls_for("send") == []


async def test_runs_list_shows_the_callers_own_runs(gateway, temporal):
    await published(gateway, "support-triage")
    async with stack(gateway, temporal), serve_mcp(gateway) as gw:
        mine = (await tool(gw, "support-triage", TRIAGE)).structured_content["run"]
        await tool(gw, "support-triage", TRIAGE, credential=token(gw, sub="bob"))
        listed = (await tool(gw, "runs.list", {})).structured_content["runs"]
        assert [r["run"] for r in listed] == [mine]
        assert listed[0]["agent"] == "support-triage" and listed[0]["status"] == "succeeded"
        filtered = await tool(gw, "runs.list", {"status": "failed"})
        assert filtered.structured_content["runs"] == []


@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        ("runs.get", {}),
        ("runs.get", {"run": 42}),
        ("runs.get", {"run": "x", "extra": 1}),
        ("runs.list", {"limit": 0}),
        ("runs.list", {"limit": True}),
        ("runs.list", {"status": "sleeping"}),
        ("runs.list", {"agent": ""}),
        ("runs.list", {"since": "yesterday"}),
    ],
)
async def test_bad_run_tool_arguments_are_errors_the_model_can_fix(
    gateway, temporal, name, arguments
):
    async with stack(gateway, temporal), serve_mcp(gateway) as gw:
        answer = await tool(gw, name, arguments)
    assert answer.is_error is True
    assert answer.structured_content["error"]["code"] == "invalid_input"


# --- the Tasks extension -----------------------------------------------------------------


async def test_the_server_advertises_tasks(gateway, temporal):
    async with stack(gateway, temporal), serve_mcp(gateway) as gw:
        found = await rpc(gw, "server/discover", {})
    assert found["result"]["capabilities"]["extensions"] == {TASKS: {}}


async def test_a_slow_call_is_a_task_for_a_client_that_asked_and_a_handle_otherwise(
    gateway, temporal
):
    await published(gateway, "support-triage")
    async with stack(gateway, temporal, models=slow_models()), serve_mcp(gateway) as gw:
        gw["adapter"].sync_seconds = 0.2
        call = {"name": "support-triage", "arguments": TRIAGE}
        plain = await rpc(gw, "tools/call", call, tasks=False, name="support-triage")
        assert plain["result"]["structuredContent"]["status"] == "running"
        assert plain["result"]["resultType"] == "complete"
        task = (await rpc(gw, "tools/call", call, name="support-triage"))["result"]
        assert task["resultType"] == "task" and task["status"] == "working"
        assert task["taskId"].startswith("exec_") and task["pollIntervalMs"] == 5000
        assert task["ttlMs"] is None and task["createdAt"] and task["lastUpdatedAt"]
        done = await until_done(gw, task["taskId"])
        assert done["status"] == "completed" and done["resultType"] == "complete"
        # What the call would have returned, had it finished in time.
        assert done["result"]["isError"] is False
        assert done["result"]["structuredContent"] == {
            "run": task["taskId"],
            "status": "succeeded",
            "output": {"category": "billing", "ticket_filed": False},
        }


async def test_a_quick_call_isnt_a_task_even_for_a_client_that_could_take_one(gateway, temporal):
    await published(gateway, "support-triage")
    async with stack(gateway, temporal), serve_mcp(gateway) as gw:
        call = {"name": "support-triage", "arguments": TRIAGE}
        answered = (await rpc(gw, "tools/call", call, name="support-triage"))["result"]
    assert answered["resultType"] == "complete"
    assert answered["structuredContent"]["status"] == "succeeded"


async def test_a_task_waiting_for_approval_is_working_never_input_required(gateway, temporal):
    await published(gateway, "invoice-reminders")
    ex = reminder_executors()
    async with stack(gateway, temporal, **ex), serve_mcp(gateway) as gw:
        call = {"name": "invoice-reminders", "arguments": {"customer_id": "c_1"}}
        task = (await rpc(gw, "tools/call", call, name="invoice-reminders"))["result"]
        assert task["resultType"] == "task" and task["status"] == "working"
        assert "finance_manager to approve it in the approvals inbox" in task["statusMessage"]
        got = (await rpc(gw, "tasks/get", {"taskId": task["taskId"]}))["result"]
        assert got["status"] == "working" and "inputRequests" not in got
        # Nothing the client sends can approve it.
        ack = await rpc(
            gw, "tasks/update", {"taskId": task["taskId"], "inputResponses": {"approve": "yes"}}
        )
        assert ack["result"]["resultType"] == "complete"
        still = (await rpc(gw, "tasks/get", {"taskId": task["taskId"]}))["result"]
        assert still["status"] == "working"
        assert ex["connectors"].calls_for("send") == []
        # Cancelling it cancels the run.
        ack = await rpc(gw, "tasks/cancel", {"taskId": task["taskId"]})
        assert ack["result"]["resultType"] == "complete"
        cancelled = (await rpc(gw, "tasks/get", {"taskId": task["taskId"]}))["result"]
        assert cancelled["status"] == "cancelled"
        assert ex["connectors"].calls_for("send") == []


async def test_a_failed_run_completes_its_task_with_the_calls_error_result(gateway, temporal):
    from .test_runs import example

    spec = example("support-triage")
    next(n for n in spec["workflow"]["nodes"] if n["id"] == "classify")["timeout_seconds"] = 1
    await published(gateway, "support-triage", spec=spec)
    async with stack(gateway, temporal, models=slow_models(3)), serve_mcp(gateway) as gw:
        gw["adapter"].sync_seconds = 0.2
        call = {"name": "support-triage", "arguments": TRIAGE}
        task = (await rpc(gw, "tools/call", call, name="support-triage"))["result"]
        done = await until_done(gw, task["taskId"])
    assert done["status"] == "completed" and done["result"]["isError"] is True
    assert done["result"]["structuredContent"]["status"] == "failed"


async def test_a_task_is_only_its_callers(gateway, temporal):
    await published(gateway, "support-triage")
    async with stack(gateway, temporal), serve_mcp(gateway) as gw:
        run = (await tool(gw, "support-triage", TRIAGE)).structured_content["run"]
        for credential in (token(gw, sub="bob"), token(gw, organization=["globex"], sub="eve")):
            for method in ("tasks/get", "tasks/cancel", "tasks/update"):
                refused = await rpc(gw, method, {"taskId": run, "inputResponses": {}},
                                    credential=credential)  # fmt: skip
                assert refused["error"]["message"] == f"Unknown task: {run}", method
        unknown = await rpc(gw, "tasks/get", {"taskId": "exec_nope"})
        assert unknown["error"]["message"] == "Unknown task: exec_nope"
        mine = (await rpc(gw, "tasks/get", {"taskId": run}))["result"]
        assert mine["status"] == "completed"


async def test_tasks_methods_need_the_extension_declared(gateway, temporal):
    """The extension's rule (#192, conformance sep-2663-tasks-methods-non-declaring): a
    client that didn't declare it gets 'missing capability', never a task's state."""
    import mcp_types as types

    await published(gateway, "support-triage")
    async with stack(gateway, temporal), serve_mcp(gateway) as gw:
        run = (await tool(gw, "support-triage", TRIAGE)).structured_content["run"]
        for method in ("tasks/get", "tasks/cancel", "tasks/update"):
            refused = await rpc(gw, method, {"taskId": run, "inputResponses": {}}, tasks=False)
            assert refused["error"]["code"] == types.MISSING_REQUIRED_CLIENT_CAPABILITY, method
            assert refused["error"]["data"] == {"requiredCapabilities": {"extensions": {TASKS: {}}}}
            assert refused["id"] == 7


async def test_runs_result_waits_for_the_run_so_a_model_needn_t(gateway, temporal):
    """#192, live: a model in an MCP app can't wait between checks, so it asked again
    and again, and gave up. runs.result waits for the run, up to the call's budget."""
    await published(gateway, "support-triage")
    async with stack(gateway, temporal, models=slow_models(1.0)), serve_mcp(gateway) as gw:
        gw["adapter"].sync_seconds = 0.2
        run = (await tool(gw, "support-triage", TRIAGE)).structured_content["run"]
        gw["adapter"].sync_seconds = 5.0
        started = time.monotonic()
        done = (await tool(gw, "runs.result", {"run": run})).structured_content
        assert done["status"] == "succeeded", done  # one call, not a loop
        assert time.monotonic() - started < 4.5
        # It waits only so long: a run still going answers what it waits on.
        gw["adapter"].sync_seconds = 0.2
        slow = (await tool(gw, "support-triage", TRIAGE)).structured_content["run"]
        early = (await tool(gw, "runs.result", {"run": slow})).structured_content
        assert early["status"] == "running" and early["check_with"] == "runs.result"
