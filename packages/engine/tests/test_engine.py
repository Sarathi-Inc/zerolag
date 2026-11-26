import json

import pytest
from conftest import EXAMPLES, Harness, example, find, spec_of

from agent_engine import (
    ExecutionRecord,
    FailureReason,
    FakeConnectors,
    FakeModels,
    InputNotValid,
    NodeError,
    RecordingEmitter,
    RunStatus,
    SignalRejected,
    SpecNotValid,
    StepResult,
    payload_hash,
)
from agent_spec import load_spec

TRIAGE_INPUT = {"message": "I was charged twice", "customer_email": "a@example.com"}


def triage(**responses):
    models = FakeModels(
        {"classify": responses.pop("classify", {"category": "billing", "urgent": True})}
    )
    connectors = FakeConnectors({"file_ticket": responses.pop("file_ticket", {"ticket_id": "T-1"})})
    return Harness(spec_of("support-triage"), models=models, connectors=connectors)


def instances(record: ExecutionRecord, event: str) -> list[str]:
    return [t["instance"] for t in record.trace if t["event"] == event]


# --- end to end ---------------------------------------------------------------


def test_urgent_message_files_a_ticket():
    h = triage()
    run = h.engine.start(TRIAGE_INPUT)
    assert run.status is RunStatus.SUCCEEDED
    assert run.output == {"category": "billing", "ticket_filed": True}
    call = h.executors["connectors"].calls[0]
    assert call.input == {
        "requester": "a@example.com",
        "category": "billing",
        "body": "I was charged twice",
        "priority": "high",
    }
    # execution, node instance, and a fingerprint of the exact request (§10)
    assert call.idempotency_key.startswith("exec_1:file_ticket:")
    assert len(call.idempotency_key.rsplit(":", 1)[1]) == 16


def test_non_urgent_message_skips_the_ticket():
    h = triage(classify={"category": "other", "urgent": False})
    run = h.engine.start(TRIAGE_INPUT)
    assert run.output == {"category": "other", "ticket_filed": False}
    assert h.executors["connectors"].calls == []


def test_failure_path_reads_the_error():
    h = triage(file_ticket=NodeError("connector_error", "helpdesk is down"))
    run = h.engine.start(TRIAGE_INPUT)
    assert run.status is RunStatus.SUCCEEDED
    assert run.output == {
        "category": "billing",
        "ticket_filed": False,
        "error_code": "connector_error",
    }


def test_input_is_validated_against_the_contract():
    h = triage()
    with pytest.raises(InputNotValid):
        h.engine.start({"message": "hi"})


def test_invalid_spec_is_refused():
    spec = load_spec(EXAMPLES / "invalid" / "cycle.yaml")
    with pytest.raises(SpecNotValid):
        Harness(spec)


def test_output_is_validated_against_the_contract():
    data = example("support-triage")
    # An untyped model output can reach the end node with the wrong type at run time.
    find(data, "classify")["output_schema"] = {
        "type": "object",
        "required": ["category", "urgent"],
        "properties": {"urgent": {"type": "boolean"}},
    }
    h = Harness(
        spec_of(data),
        models=FakeModels({"classify": {"category": 42, "urgent": False}}),
        connectors=FakeConnectors(),
    )
    run = h.engine.start(TRIAGE_INPUT)
    assert run.status is RunStatus.FAILED
    assert run.error["code"] == "internal_error"
    assert "contract.output" in run.error["message"]


def test_idempotent_admission():
    h = triage()
    first = h.engine.start(TRIAGE_INPUT, idempotency_key="req-1")
    second = h.engine.start(TRIAGE_INPUT, idempotency_key="req-1")
    assert first.execution_id == second.execution_id
    assert len(h.executors["connectors"].calls) == 1


def test_every_checkpoint_is_json():
    h = triage()
    run = h.engine.start(TRIAGE_INPUT)
    assert h.store.saves >= 5
    assert ExecutionRecord.from_json(run.to_json()).journal == run.journal


# --- retries and failure reasons ------------------------------------------------


def test_retry_then_succeed():
    rate_limited = NodeError("rate_limited")
    h = triage(classify=[rate_limited, rate_limited, {"category": "billing", "urgent": False}])
    run = h.engine.start(TRIAGE_INPUT)
    assert run.status is RunStatus.SUCCEEDED
    assert run.journal["classify"]["attempts"] == 3
    assert len(h.clock.slept) == 2
    assert all(0 <= s <= 4 for s in h.clock.slept)


def test_retry_exhausted():
    h = triage(classify=NodeError("rate_limited"))
    run = h.engine.start(TRIAGE_INPUT)
    assert run.status is RunStatus.FAILED
    assert run.error["reason"] == FailureReason.RETRY_EXHAUSTED
    assert run.error["attempts"] == 3
    assert run.error["node"] == "classify"


def test_non_retryable_fails_immediately():
    h = triage(classify=NodeError("not_authorized"))
    run = h.engine.start(TRIAGE_INPUT)
    assert run.error["reason"] == FailureReason.NON_RETRYABLE
    assert len(h.executors["models"].calls) == 1


def test_model_output_must_match_its_schema():
    h = triage(classify={"category": "weather", "urgent": True})
    run = h.engine.start(TRIAGE_INPUT)
    assert run.status is RunStatus.FAILED
    assert run.error["code"] == "model_provider_error"
    assert run.error["reason"] == FailureReason.RETRY_EXHAUSTED  # model_provider_error is retryable


def test_node_timeout():
    data = example("support-triage")
    find(data, "classify")["timeout_seconds"] = 5
    h = Harness(spec_of(data), models=FakeModels(), connectors=FakeConnectors())

    def slow(call):
        h.clock.advance(30)
        return {"category": "billing", "urgent": False}

    h.executors["models"].responses["classify"] = slow
    run = h.engine.start(TRIAGE_INPUT)
    assert run.error["code"] == "execution_timed_out"
    assert run.error["reason"] == FailureReason.TIMEOUT


# --- crash recovery ---------------------------------------------------------------


def test_killed_worker_resumes_from_checkpoint():
    h = triage()
    h.executors["connectors"].responses["file_ticket"] = [RuntimeError("worker killed")]
    with pytest.raises(RuntimeError):
        h.engine.start(TRIAGE_INPUT)
    # file_ticket has side effects, so it was journaled as dispatched first.
    record = h.store.load("exec_1")
    assert record.status is RunStatus.RUNNING
    assert record.journal["file_ticket"]["status"] == "dispatched"

    restarted = h.make_engine()
    run = restarted.resume("exec_1")
    assert run.status is RunStatus.NEEDS_RECONCILIATION
    assert len(h.executors["connectors"].calls) == 1  # never blindly repeated
    assert len(h.executors["models"].calls) == 1  # completed work is not redone

    run = restarted.reconcile("exec_1", "file_ticket", succeeded=True, output={"ticket_id": "T-9"})
    assert run.status is RunStatus.SUCCEEDED
    assert run.output["ticket_filed"] is True
    assert len(h.executors["connectors"].calls) == 1


def test_crash_before_a_read_only_call_reruns_it():
    h = triage()
    script = iter([RuntimeError("worker killed"), {"category": "other", "urgent": False}])
    h.executors["models"].responses["classify"] = lambda call: next(script)
    with pytest.raises(RuntimeError):
        h.engine.start(TRIAGE_INPUT)
    run = h.make_engine().resume("exec_1")
    assert run.status is RunStatus.SUCCEEDED
    assert len(h.executors["models"].calls) == 2


def test_resume_does_not_repeat_completed_nodes():
    h = triage()
    run = h.engine.start(TRIAGE_INPUT)
    before = len(run.trace)
    again = h.make_engine().resume(run.execution_id)
    assert len(again.trace) == before  # terminal runs are returned as-is
    assert len(h.executors["models"].calls) == 1


# --- approval -----------------------------------------------------------------------

INVOICES = {
    "invoices": [
        {"invoice_id": "inv_1", "amount_due": 10.0, "currency": "USD"},
        {"invoice_id": "inv_2", "amount_due": 20.0, "currency": "USD"},
    ]
}


def reminders(invoices=INVOICES, data=None):
    models = FakeModels(
        {
            "draft": lambda call: {
                "subject": f"Invoice {call.input['invoice']['invoice_id']}",
                "body": "...",
            }
        }
    )
    connectors = FakeConnectors({"list_overdue": invoices, "send": {"sent": True}})
    return Harness(spec_of(data or "invoice-reminders"), models=models, connectors=connectors)


def test_foreach_drafts_each_item_then_waits_for_approval():
    h = reminders()
    run = h.engine.start({"customer_id": "c_1"})
    assert run.status is RunStatus.WAITING
    assert [c.instance for c in h.executors["models"].calls] == [
        "drafts[inv_1]/draft",
        "drafts[inv_2]/draft",
    ]
    [pending] = run.pending
    assert pending["instance"] == "approve"
    assert pending["payload"]["messages"][1]["subject"] == "Invoice inv_2"
    assert pending["payload_hash"] == payload_hash(pending["payload"])
    assert h.executors["connectors"].calls_for("send") == []


def approve(h, run, **overrides):
    pending = run.pending[0]
    args = {
        "token": "tok_secret",
        "decision": "approved",
        "approver": "u_1",
        "role": "finance_manager",
        "payload_hash": pending["payload_hash"],
    }
    args.update(overrides)
    return h.engine.approve(run.execution_id, pending["instance"], **args)


def test_approved_batch_is_sent():
    h = reminders()
    run = approve(h, h.engine.start({"customer_id": "c_1"}))
    assert run.status is RunStatus.SUCCEEDED
    assert run.output == {"status": "sent"}
    [send] = h.executors["connectors"].calls_for("send")
    assert [m["subject"] for m in send.input["messages"]] == ["Invoice inv_1", "Invoice inv_2"]
    assert len(h.executors["models"].calls) == 2  # drafts were replayed, not redrafted


def test_rejected_batch_is_not_sent():
    h = reminders()
    run = approve(h, h.engine.start({"customer_id": "c_1"}), decision="rejected")
    assert run.output == {"status": "rejected"}
    assert h.executors["connectors"].calls_for("send") == []


@pytest.mark.parametrize(
    "overrides",
    [
        {"token": "guessed"},
        {"role": "intern"},
        {"payload_hash": "sha256:" + "0" * 64},
        {"decision": "maybe"},
    ],
)
def test_bad_approvals_are_rejected(overrides):
    h = reminders()
    run = h.engine.start({"customer_id": "c_1"})
    with pytest.raises(SignalRejected):
        approve(h, run, **overrides)
    assert h.engine.get(run.execution_id).status is RunStatus.WAITING


def test_duplicate_approval_is_rejected():
    h = reminders()
    waiting = h.engine.start({"customer_id": "c_1"})
    approve(h, waiting)
    with pytest.raises(SignalRejected):
        approve(h, waiting)  # same token and hash, but the approval was already decided
    assert len(h.executors["connectors"].calls_for("send")) == 1


def test_approval_expires():
    h = reminders()
    run = h.engine.start({"customer_id": "c_1"})
    h.clock.advance(172_801)
    with pytest.raises(SignalRejected):
        approve(h, run)
    run = h.engine.resume(run.execution_id)
    assert run.status is RunStatus.FAILED
    assert run.error["node"] == "approve"
    assert run.error["reason"] == FailureReason.TIMEOUT


def test_run_deadline():
    h = reminders()
    run = h.engine.start({"customer_id": "c_1"})
    h.clock.advance(259_201)
    run = h.engine.resume(run.execution_id)
    assert run.status is RunStatus.FAILED
    assert run.error["code"] == "execution_timed_out"


def test_cancel_a_waiting_run():
    h = reminders()
    run = h.engine.start({"customer_id": "c_1"})
    run = h.engine.cancel(run.execution_id)
    assert run.status is RunStatus.CANCELLED
    assert run.error["reason"] == FailureReason.CANCELLED
    with pytest.raises(SignalRejected):
        approve(h, run)


def test_nothing_due_ends_early():
    h = reminders(invoices={"invoices": []})
    run = h.engine.start({"customer_id": "c_1"})
    assert run.output == {"status": "nothing_due"}


# --- foreach limits -------------------------------------------------------------------


def test_foreach_max_items():
    data = example("invoice-reminders")
    find(data, "drafts")["max_items"] = 1  # the connector may still return up to 25
    h = reminders(data=data)
    run = h.engine.start({"customer_id": "c_1"})
    assert run.status is RunStatus.FAILED
    assert run.error["code"] == "limit_reached"


def test_foreach_duplicate_keys():
    dup = {"invoices": [INVOICES["invoices"][0], INVOICES["invoices"][0]]}
    run = reminders(invoices=dup).engine.start({"customer_id": "c_1"})
    assert run.status is RunStatus.FAILED
    assert "duplicate item key" in run.error["message"]


def test_foreach_budget():
    h = reminders(
        invoices={
            "invoices": [
                {"invoice_id": f"inv_{i}", "amount_due": 1.0, "currency": "USD"} for i in range(3)
            ]
        }
    )
    h.executors["models"].responses["draft"] = StepResult(
        {"subject": "s", "body": "b"}, cost_credits=8
    )
    run = h.engine.start({"customer_id": "c_1"})
    assert run.status is RunStatus.FAILED
    assert run.error["code"] == "budget_exceeded"
    assert len(h.executors["models"].calls) == 2  # the third item never ran


# --- parallel -------------------------------------------------------------------------


def brief(data=None, **responses):
    connectors = FakeConnectors(
        {
            "get_account": responses.get("get_account", {"name": "Acme", "owner": "u_1"}),
            "list_invoices": responses.get("list_invoices", {"invoices": []}),
        }
    )
    models = FakeModels({"summarise": {"brief": "Acme is a new account."}})
    return Harness(spec_of(data or "account-brief"), models=models, connectors=connectors)


def test_parallel_all_success():
    h = brief()
    run = h.engine.start({"account_id": "a_1"})
    assert run.output == {"account_id": "a_1", "brief": "Acme is a new account."}
    assert run.journal["gather"]["output"]["branches"]["crm"]["name"] == "Acme"
    assert h.executors["models"].calls[0].input["data"]["account"]["owner"] == "u_1"


def test_parallel_fail_fast_cancels_remaining_branches():
    h = brief(get_account=NodeError("not_authorized"))
    run = h.engine.start({"account_id": "a_1"})
    assert run.output["brief"] == "Account data is temporarily unavailable."
    assert h.executors["connectors"].calls_for("list_invoices") == []
    assert "gather/billing/" in instances(run, "cancelled")


def with_join(join: str, failure_policy: str = "wait_all"):
    data = example("account-brief")
    gather = find(data, "gather")
    gather["join"] = join
    gather["failure_policy"] = failure_policy
    end = find(data, "done")
    end["output"]["brief"] = {"const": "ok"}
    find(data, "prepare")["output"] = {
        "account": {"const": {}},
        "invoices": {"const": []},
    }
    return data


def test_parallel_any_success_takes_the_first_success():
    h = brief(with_join("any_success"), get_account=NodeError("not_authorized"))
    run = h.engine.start({"account_id": "a_1"})
    assert run.status is RunStatus.SUCCEEDED
    assert run.journal["gather"]["output"] == {"winner": "billing", "output": {"invoices": []}}


def test_parallel_best_effort_reports_each_branch():
    h = brief(with_join("best_effort"), get_account=NodeError("not_authorized"))
    run = h.engine.start({"account_id": "a_1"})
    branches = run.journal["gather"]["output"]["branches"]
    assert branches["crm"]["status"] == "failed"
    assert branches["crm"]["error"]["code"] == "not_authorized"
    assert branches["billing"] == {"status": "succeeded", "output": {"invoices": []}}


def test_parallel_wait_all_runs_every_branch_then_fails():
    h = brief(with_join("all_success", "wait_all"), get_account=NodeError("not_authorized"))
    run = h.engine.start({"account_id": "a_1"})
    assert len(h.executors["connectors"].calls_for("list_invoices")) == 1
    assert run.journal["gather"]["status"] == "failed"


# --- wait and signals -------------------------------------------------------------------


def orders():
    return Harness(spec_of("order-status-follow-up"), emitter=RecordingEmitter())


def test_wait_then_signal():
    h = orders()
    run = h.engine.start({"order_id": "o_1", "priority": "express"})
    [pending] = run.pending
    assert pending["instance"] == "wait_express"
    run = h.engine.signal(
        run.execution_id,
        "wait_express",
        token="tok_secret",
        signal="order_shipped",
        payload={"carrier": "DHL"},
    )
    assert run.output == {"order_id": "o_1", "outcome": "shipped"}
    assert h.executors["emitter"].calls[0].payload == {"order_id": "o_1", "event": "order.shipped"}


def test_condition_guard_picks_standard_when_priority_is_absent():
    h = orders()
    run = h.engine.start({"order_id": "o_2"})
    assert run.pending[0]["instance"] == "wait_standard"


def test_wait_timeout_escalates():
    h = orders()
    run = h.engine.start({"order_id": "o_1", "priority": "express"})
    h.clock.advance(86_401)
    with pytest.raises(SignalRejected):
        h.engine.signal(
            run.execution_id, "wait_express", token="tok_secret", signal="order_shipped"
        )
    run = h.engine.resume(run.execution_id)
    assert run.output == {"order_id": "o_1", "outcome": "escalated"}


@pytest.mark.parametrize(
    "kwargs",
    [
        {"token": "tok_secret", "signal": "order_cancelled"},
        {"token": "nope", "signal": "order_shipped"},
        {"token": "tok_secret", "signal": "order_shipped", "payload": {"carrier": 7}},
    ],
)
def test_bad_signals_are_rejected(kwargs):
    h = orders()
    run = h.engine.start({"order_id": "o_1", "priority": "express"})
    with pytest.raises(SignalRejected):
        h.engine.signal(run.execution_id, "wait_express", **kwargs)


def test_signal_for_the_wrong_node_is_rejected():
    h = orders()
    run = h.engine.start({"order_id": "o_1", "priority": "express"})
    with pytest.raises(SignalRejected):
        h.engine.signal(
            run.execution_id, "wait_standard", token="tok_secret", signal="order_shipped"
        )


def test_trace_records_history_once():
    h = orders()
    run = h.engine.start({"order_id": "o_1", "priority": "express"})
    run = h.engine.signal(
        run.execution_id,
        "wait_express",
        token="tok_secret",
        signal="order_shipped",
        payload={"carrier": "UPS"},
    )
    assert instances(run, "succeeded").count("pick_deadline") == 1  # replay is silent
    json.dumps(run.trace)


def test_engine_works_from_async_code():
    """Engine is synchronous, but async callers (an API handler) can use it too."""
    import asyncio

    async def handler():
        return triage().engine.start(TRIAGE_INPUT)

    run = asyncio.run(handler())
    assert run.status is RunStatus.SUCCEEDED


def test_retries_reuse_the_idempotency_key():
    h = triage(file_ticket=[NodeError("rate_limited"), {"ticket_id": "T-1"}])
    data = example("support-triage")
    find(data, "file_ticket")["retry_policy"] = "transient"
    data["retry_policies"]["transient"]["retryable_errors"].append("rate_limited")
    h = Harness(spec_of(data), **h.executors)
    h.engine.start(TRIAGE_INPUT)
    keys = {c.idempotency_key for c in h.executors["connectors"].calls_for("file_ticket")}
    assert len(h.executors["connectors"].calls_for("file_ticket")) == 2
    assert len(keys) == 1  # the same request keeps its key, so the provider can dedupe


def test_changed_request_gets_a_new_operation():
    from agent_engine.operations import idempotency_key, operation_id, request_hash

    a = request_hash("helpdesk", "tickets.create", {"body": "hi"})
    b = request_hash("helpdesk", "tickets.create", {"body": "hi!"})
    assert a != b
    assert request_hash("helpdesk", "tickets.create", {"body": "hi"}) == a  # canonical
    assert idempotency_key("e", "n", a) != idempotency_key("e", "n", b)
    assert operation_id("e", "n", a) != operation_id("e", "n", b)


def test_dispatched_entries_record_the_operation():
    h = triage()
    h.executors["connectors"].responses["file_ticket"] = [RuntimeError("worker killed")]
    with pytest.raises(RuntimeError):
        h.engine.start(TRIAGE_INPUT)
    entry = h.store.load("exec_1").journal["file_ticket"]
    assert entry["status"] == "dispatched"
    assert entry["request_hash"].startswith("sha256:")
    assert entry["operation_id"].startswith("op_")


def test_a_list_is_built_in_order_and_an_absent_item_is_left_out():
    """`{list: [...]}` (ADR 0004, amended in #247): what a connector takes as an array,
    such as an email's recipients or attachments, from references and constants."""
    data = {
        "schema_version": "0.2.0", "id": "lists", "version": "1.0.0",
        "metadata": {"name": "Lists", "description": "Builds a list.", "owner": "t"},
        "contract": {
            "input": {"type": "object", "required": ["to"],
                      "properties": {"to": {"type": "string"}, "cc": {"type": "string"}}},
            "output": {"type": "object", "required": ["people"],
                       "properties": {"people": {"type": "array",
                                                 "items": {"type": "string"}}}},
        },
        "limits": {"max_duration_seconds": 60, "max_cost_credits": 1, "max_model_tokens": 1,
                   "max_connector_calls": 1, "max_parallel_nodes": 1, "max_payload_bytes": 65536,
                   "max_nesting_depth": 1, "max_expression_length": 200,
                   "max_expression_depth": 8},
        "workflow": {"nodes": [
            {"id": "start", "type": "start", "on_success": "done"},
            {"id": "done", "type": "end", "output": {"people": {"list": [
                {"ref": "input.to"}, {"ref": "input.cc"}, {"const": "audit@example.com"}]}}},
        ]},
    }  # fmt: skip
    h = Harness(spec_of(data))
    both = h.engine.start({"to": "a@example.com", "cc": "b@example.com"})
    assert both.status is RunStatus.SUCCEEDED, both
    assert both.output == {"people": ["a@example.com", "b@example.com", "audit@example.com"]}
    h = Harness(spec_of(data))
    no_cc = h.engine.start({"to": "a@example.com"})
    assert no_cc.output == {"people": ["a@example.com", "audit@example.com"]}
