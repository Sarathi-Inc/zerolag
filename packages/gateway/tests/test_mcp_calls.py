"""Calling an agent over MCP (ADR 0015 §4 and §6, #189).

Real Postgres, a real Temporal test server and worker, the gateway, and the SDK's own
client: only model and connector calls are fakes.
"""

import time

import mcp_types as types
import pytest
from mcp.shared.exceptions import MCPError

from agent_gateway.mcp_calls import IDEMPOTENCY_KEY

from .conftest import MCP_AUDIENCE, mcp_client, serve_mcp
from .test_runs import (
    TRIAGE,
    example,
    published,
    reminder_executors,
    stack,
    temporal,
    triage_models,
)

__all__ = ["temporal"]  # the session's Temporal test server, from test_runs


def token(gw, *roles, **claims):
    return gw["issuer"].token(
        aud=MCP_AUDIENCE, realm_access={"roles": list(roles or ("member",))}, **claims
    )


async def call(gw, name, arguments, *, credential=None, meta=None):
    async with mcp_client(gw["app"], credential or token(gw)) as client:
        await client.list_tools()  # as an app does: it knows the tool's schema first
        return await client.call_tool(name, arguments, meta=meta)


async def refused(gw, name, arguments, *, credential=None, meta=None) -> MCPError:
    """A call the server refuses with a JSON-RPC error. Caught inside the client: an
    error leaving it comes out wrapped by its task group."""
    async with mcp_client(gw["app"], credential or token(gw)) as client:
        await client.list_tools()
        with pytest.raises(MCPError) as caught:
            await client.call_tool(name, arguments, meta=meta)
    return caught.value


async def test_a_quick_run_answers_with_its_result(gateway, temporal):
    await published(gateway, "support-triage")
    async with stack(gateway, temporal) as ex, serve_mcp(gateway) as gw:
        result = await call(gw, "support-triage", TRIAGE)
        assert result.is_error is False
        body = result.structured_content
        assert body["status"] == "succeeded" and body["run"]
        assert body["output"] == {"category": "billing", "ticket_filed": True}
        assert len(ex["models"].calls) == 1
        # The run is an ordinary run: REST sees it, as the caller's.
        rest = await gw["client"].get(
            f"/v1/runs/{body['run']}", headers={"Authorization": f"Bearer {gw['issuer'].token()}"}
        )
        assert rest.json()["status"] == "succeeded"
        assert rest.json()["principal_id"] == "alice-subject"
        assert rest.json()["channel"] == "mcp"  # where it was started from (#191)
        got = await call(gw, "runs.get", {"run": body["run"]})
        assert got.structured_content["channel"] == "mcp"
        listed = await call(gw, "runs.list", {})
        assert [r["channel"] for r in listed.structured_content["runs"]] == ["mcp"]


async def test_a_run_waiting_for_approval_says_on_whom_and_nothing_happens(gateway, temporal):
    await published(gateway, "invoice-reminders")
    ex = reminder_executors()
    async with stack(gateway, temporal, **ex), serve_mcp(gateway) as gw:
        result = await call(gw, "invoice-reminders", {"customer_id": "c_1"})
        assert result.is_error is False
        body = result.structured_content
        assert body["status"] == "waiting"
        assert body["waiting_on"] == "a finance_manager to approve it in the approvals inbox"
        assert body["check_with"] == "runs.result" and "output" not in body
        assert ex["connectors"].calls_for("send") == []


async def test_a_slow_run_answers_at_once_with_its_handle(gateway, temporal):
    def slow(call):
        time.sleep(1.5)
        return {"category": "billing", "urgent": False}

    await published(gateway, "support-triage")
    async with stack(gateway, temporal, models=triage_models(slow)), serve_mcp(gateway) as gw:
        gw["adapter"].sync_seconds = 0.3
        started = time.monotonic()
        result = await call(gw, "support-triage", TRIAGE)
        assert time.monotonic() - started < 1.4
        body = result.structured_content
        assert result.is_error is False and body["status"] == "running" and body["run"]
        assert body["check_with"] == "runs.result"


async def test_a_failed_run_is_an_error_result_with_its_reason(gateway, temporal):
    spec = example("support-triage")
    next(n for n in spec["workflow"]["nodes"] if n["id"] == "classify")["timeout_seconds"] = 1

    def slow(call):
        time.sleep(3)
        return {"category": "billing", "urgent": False}

    await published(gateway, "support-triage", spec=spec)
    async with stack(gateway, temporal, models=triage_models(slow)), serve_mcp(gateway) as gw:
        result = await call(gw, "support-triage", TRIAGE)
    assert result.is_error is True
    body = result.structured_content
    assert body["status"] == "failed" and body["run"]
    assert body["error"]["code"] in ("timeout", "execution_timed_out")


async def test_bad_input_is_an_error_the_model_can_fix(gateway, temporal):
    await published(gateway, "support-triage")
    async with stack(gateway, temporal) as ex, serve_mcp(gateway) as gw:
        result = await call(gw, "support-triage", {"message": "hi"})  # no customer_email
    assert result.is_error is True
    error = result.structured_content["error"]
    assert error["code"] == "invalid_input" and "customer_email" in error["message"]
    assert result.content[0].text.startswith("invalid_input: ")
    assert ex["models"].calls == []


async def test_an_unbound_connector_says_so(gateway, temporal):
    await published(gateway, "support-triage", bind=False)
    async with stack(gateway, temporal), serve_mcp(gateway) as gw:
        result = await call(gw, "support-triage", TRIAGE)
    assert result.is_error is True
    assert result.structured_content["error"]["code"] == "connection_required"


async def test_no_credit_left_says_so(gateway, temporal):
    from decimal import Decimal

    from platform_db.ledger import Ledger

    await published(gateway, "support-triage")
    async with stack(gateway, temporal) as ex, serve_mcp(gateway) as gw:
        gw["app"].state.runs.ledger = Ledger(gw["db"])
        balance = await gw["app"].state.runs.ledger.balance(gw["acme"])
        assert balance.available <= Decimal(0)  # a new tenant has no credit
        result = await call(gw, "support-triage", TRIAGE)
    assert result.is_error is True
    assert result.structured_content["error"]["code"] == "budget_exceeded"
    assert ex["models"].calls == []


async def test_too_many_active_runs_is_retryable_with_when(gateway, temporal):
    from platform_db.callers import CallerLimits

    def slow(call):
        time.sleep(1.5)
        return {"category": "billing", "urgent": False}

    await published(gateway, "support-triage")
    callers = CallerLimits(gateway["db"], max_active_runs=1)
    async with (
        stack(gateway, temporal, models=triage_models(slow), callers=callers),
        serve_mcp(gateway) as gw,
    ):
        gw["adapter"].sync_seconds = 0.2
        first = await call(gw, "support-triage", TRIAGE)
        assert first.structured_content["status"] == "running"
        second = await call(gw, "support-triage", TRIAGE)
    assert second.is_error is True
    error = second.structured_content["error"]
    assert error["code"] == "rate_limited" and error["retryable"] is True
    assert error["retry_after_seconds"] >= 1


async def test_a_clients_key_joins_a_retry_and_no_key_never_joins(gateway, temporal):
    await published(gateway, "support-triage")
    async with stack(gateway, temporal) as ex, serve_mcp(gateway) as gw:
        meta = {IDEMPOTENCY_KEY: "order-42"}
        first = await call(gw, "support-triage", TRIAGE, meta=meta)
        again = await call(gw, "support-triage", TRIAGE, meta=meta)
        assert first.structured_content["run"] == again.structured_content["run"]
        bob = token(gw, sub="bob")
        other = await call(gw, "support-triage", TRIAGE, credential=bob, meta=meta)
        assert other.structured_content["run"] != first.structured_content["run"]
        # Without a key, the same call is a new run: never someone's earlier one.
        a = await call(gw, "support-triage", TRIAGE)
        b = await call(gw, "support-triage", TRIAGE)
        assert a.structured_content["run"] != b.structured_content["run"]
        assert len(ex["models"].calls) == 4


@pytest.mark.parametrize("key", ["", "x" * 201, 42])
async def test_a_bad_key_is_refused(gateway, temporal, key):
    await published(gateway, "support-triage")
    async with stack(gateway, temporal) as ex, serve_mcp(gateway) as gw:
        error = await refused(gw, "support-triage", TRIAGE, meta={IDEMPOTENCY_KEY: key})
    assert error.code == types.INVALID_PARAMS and "idempotency-key" in error.message
    assert ex["models"].calls == []


async def test_an_agent_not_offered_to_the_caller_is_an_unknown_tool(gateway, temporal):
    await published(gateway, "support-triage")
    await published(gateway, "notes-search", bind=False)
    async with stack(gateway, temporal) as ex, serve_mcp(gateway) as gw:
        made = await gw["client"].post(
            "/v1/api-keys",
            headers={"Authorization": f"Bearer {gw['issuer'].token()}"},
            json={"name": "triage-bot", "roles": ["member"], "agents": ["support-triage"]},
        )
        key = made.json()["key"]
        for name, credential in (
            ("notes-search", key),  # exists, but not for this key
            ("no-such-agent", token(gw)),
        ):
            error = await refused(gw, name, {"query": "x"}, credential=credential)
            assert error.code == types.INVALID_PARAMS
            assert error.message == f"Unknown tool: {name}"
        globex = token(gw, organization=["globex"], sub="bob")
        error = await refused(gw, "support-triage", TRIAGE, credential=globex)  # acme's agent
        assert error.message == "Unknown tool: support-triage"
    assert ex["models"].calls == []


async def test_a_caller_who_may_not_run_agents_is_refused(gateway, temporal):
    await published(gateway, "support-triage")
    async with (
        stack(gateway, temporal) as ex,
        serve_mcp(gateway) as gw,
        mcp_client(gw["app"], token(gw, "offline_access")) as client,
    ):
        result = await client.call_tool("support-triage", TRIAGE)
    assert result.is_error is True
    assert result.structured_content["error"]["code"] == "not_authorized"
    assert ex["models"].calls == []


async def test_an_mcp_request_is_traced_with_what_it_asked(gateway, temporal):
    """#191: the request's span says the MCP method and tool, from the headers, and the
    run's channel; so Jaeger can find every call of one agent."""
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    from agent_telemetry import setup

    exporter = InMemorySpanExporter()
    setup("agent-builder-tests", exporter=exporter)
    await published(gateway, "support-triage")
    async with stack(gateway, temporal), serve_mcp(gateway) as gw:
        result = await call(gw, "support-triage", TRIAGE)
    run = result.structured_content["run"]
    requests = [
        s.attributes
        for s in exporter.get_finished_spans()
        if s.name == "POST /mcp" and s.attributes.get("mcp.method") == "tools/call"
    ]
    assert len(requests) == 1
    attributes = requests[0]
    assert attributes["mcp.name"] == "support-triage"
    assert attributes["mcp.protocol.version"] == "2026-07-28"
    assert attributes["run.channel"] == "mcp" and attributes["execution.id"] == run
    listed = [
        s.attributes for s in exporter.get_finished_spans()
        if s.name == "POST /mcp" and s.attributes.get("mcp.method") == "tools/list"
    ]  # fmt: skip
    assert listed and "mcp.name" not in listed[0]  # no name for a list
