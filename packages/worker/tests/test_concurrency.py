"""Concurrent branches and foreach items on Temporal (#59, acceptance #20)."""

import threading
import time

import pytest_asyncio
from temporalio.api.enums.v1 import EventType
from temporalio.testing import WorkflowEnvironment
from worker_support import example, find, running, spec_of

from agent_engine import FakeConnectors, FakeModels, NodeError, RunStatus


@pytest_asyncio.fixture(scope="module")
async def env():
    """This module's own test server.

    Fail-fast and any-success tests leave a cancelled activity running until its
    thread finishes (a sync activity can't be interrupted). On a shared server that
    in-flight activity would stop later tests from skipping time.
    """
    async with await WorkflowEnvironment.start_time_skipping() as environment:
        yield environment


def slow(seconds, value):
    def respond(call):
        time.sleep(seconds)
        return value

    return respond


def brief(join: str = "all_success", failure_policy: str = "fail_fast", **overrides: object):
    data = example("account-brief")
    gather = find(data, "gather")
    gather["join"], gather["failure_policy"] = join, failure_policy
    find(data, "done")["output"]["brief"] = {"const": "ok"}
    find(data, "prepare")["output"] = {"account": {"const": {}}, "invoices": {"const": []}}
    for path, value in overrides.items():
        target = data
        *parents, leaf = path.split(".")
        for p in parents:
            target = target[p]
        target[leaf] = value
    return spec_of(data)


def brief_executors(get_account, list_invoices):
    return {
        "connectors": FakeConnectors({"get_account": get_account, "list_invoices": list_invoices}),
        "models": FakeModels({"summarise": {"brief": "ok"}}),
    }


async def history_events(env, execution_id):
    history = await env.client.get_workflow_handle(execution_id).fetch_history()
    return [e.event_type for e in history.events]


def timed(seconds, value, spans):
    """Like `slow`, but records when each call ran."""

    def respond(call):
        start = time.monotonic()
        time.sleep(seconds)
        spans.append((start, time.monotonic()))
        return value

    return respond


async def test_branches_run_at_the_same_time(env):
    spans: list[tuple[float, float]] = []
    ex = brief_executors(
        timed(0.5, {"name": "Acme", "owner": "u_1"}, spans), timed(0.5, {"invoices": []}, spans)
    )
    async with running(env, brief(), **ex) as engine:
        run = await engine.start({"account_id": "a_1"})
        events = await history_events(env, run.execution_id)
    assert run.status is RunStatus.SUCCEEDED
    first_done = events.index(EventType.EVENT_TYPE_ACTIVITY_TASK_COMPLETED)
    scheduled = events[:first_done].count(EventType.EVENT_TYPE_ACTIVITY_TASK_SCHEDULED)
    assert scheduled == 2  # both branch calls were scheduled before either finished
    # The calls overlapped in time: each started before the other finished. Unlike a
    # wall-clock limit on the whole run, this holds however slow the machine is.
    (a_start, a_end), (b_start, b_end) = spans
    assert a_start < b_end and b_start < a_end


async def test_fail_fast_reacts_to_the_first_failure(env):
    ex = brief_executors(NodeError("not_authorized"), slow(5, {"invoices": []}))
    async with running(env, brief(), **ex) as engine:
        started = time.monotonic()
        run = await engine.start({"account_id": "a_1"})
        elapsed = time.monotonic() - started
    assert run.journal["gather"]["status"] == "failed"
    assert run.output["brief"] == "Account data is temporarily unavailable."
    assert elapsed < 3.5  # didn't wait for the 5-second branch (wide margin for slow CI)
    assert "gather/billing/" in [t["instance"] for t in run.trace if t["event"] == "cancelled"]


async def test_any_success_takes_the_first_to_finish(env):
    ex = brief_executors(slow(1, {"name": "Acme", "owner": "u_1"}), {"invoices": []})
    async with running(env, brief("any_success", "wait_all"), **ex) as engine:
        run = await engine.start({"account_id": "a_1"})
    # billing is declared second but finishes first
    assert run.journal["gather"]["output"] == {"winner": "billing", "output": {"invoices": []}}


async def test_best_effort_reports_every_branch(env):
    ex = brief_executors(NodeError("not_authorized"), slow(0.2, {"invoices": []}))
    async with running(env, brief("best_effort", "wait_all"), **ex) as engine:
        run = await engine.start({"account_id": "a_1"})
    branches = run.journal["gather"]["output"]["branches"]
    assert set(branches) == {"crm", "billing"}  # every branch reported, whichever finished first
    assert branches["crm"]["status"] == "failed"
    assert branches["billing"]["status"] == "succeeded"


async def test_foreach_respects_max_concurrency(env):
    data = example("invoice-reminders")
    find(data, "drafts")["max_concurrency"] = 2
    invoices = [{"invoice_id": f"inv_{i}", "amount_due": 1.0, "currency": "USD"} for i in range(5)]
    in_flight, peak, lock = [0], [0], threading.Lock()

    def draft(call):
        with lock:
            in_flight[0] += 1
            peak[0] = max(peak[0], in_flight[0])
        time.sleep(0.3)
        with lock:
            in_flight[0] -= 1
        return {"subject": call.input["invoice"]["invoice_id"], "body": "."}

    ex = {
        "models": FakeModels({"draft": draft}),
        "connectors": FakeConnectors({"list_overdue": {"invoices": invoices}, "send": {}}),
    }
    async with running(env, spec_of(data), **ex) as engine:
        run = await engine.start({"customer_id": "c_1"})
    assert run.status is RunStatus.WAITING
    assert peak[0] == 2
    drafts = run.journal["drafts"]["output"]
    assert [d["subject"] for d in drafts] == [f"inv_{i}" for i in range(5)]  # item order kept


# --- acceptance #20: concurrent work can't overspend --------------------------------


async def test_concurrent_branches_cannot_overspend_connector_calls(env):
    # wait_all, so the call that got the budget finishes instead of being cancelled
    spec = brief("all_success", "wait_all", **{"limits.max_connector_calls": 1})
    ex = brief_executors(slow(0.3, {"name": "Acme", "owner": "u_1"}), slow(0.3, {"invoices": []}))
    async with running(env, spec, **ex) as engine:
        run = await engine.start({"account_id": "a_1"})
    assert len(ex["connectors"].calls) == 1  # the second branch found the call already held
    failed = [k for k, v in run.journal.items() if v["status"] == "failed" and "/" in k]
    assert run.journal[failed[0]]["error"]["code"] == "limit_reached"


async def test_concurrent_items_cannot_overspend_tokens(env):
    data = example("invoice-reminders")
    data["limits"]["max_model_tokens"] = 900  # each draft may use up to 500
    ex = {
        "models": FakeModels({"draft": slow(0.3, {"subject": "s", "body": "b"})}),
        "connectors": FakeConnectors(
            {
                "list_overdue": {
                    "invoices": [
                        {"invoice_id": "a", "amount_due": 1.0, "currency": "USD"},
                        {"invoice_id": "b", "amount_due": 1.0, "currency": "USD"},
                    ]
                },
                "send": {},
            }
        ),
    }
    async with running(env, spec_of(data), **ex) as engine:
        run = await engine.start({"customer_id": "c_1"})
    # The second item can't reserve its tokens and fails at once; a foreach stops at
    # its first failure, so the first item may be cancelled before it even runs.
    assert len(ex["models"].calls) <= 1  # never both: no overspend
    assert run.status is RunStatus.FAILED
    assert run.error["code"] == "limit_reached"
