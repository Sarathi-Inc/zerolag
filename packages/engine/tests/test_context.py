"""The trusted execution envelope (#76): tenant and principal beside the data."""

import uuid
from pathlib import Path

import pytest
import yaml

from agent_engine import (
    ContextNotValid,
    Engine,
    ExecutionNotFound,
    FakeConnectors,
    FakeModels,
    InMemoryStore,
    RecordingEmitter,
    RunContext,
)
from agent_spec import parse_spec
from agent_spec.validation import validate

EXAMPLES = Path(__file__).resolve().parents[3] / "examples"
ACME = RunContext(str(uuid.uuid4()), "user_alice")
GLOBEX = RunContext(str(uuid.uuid4()), "user_bob")
INVOICES = {"invoices": [{"invoice_id": "inv_1", "amount_due": 1.0, "currency": "USD"}]}


def example(name):
    return yaml.safe_load((EXAMPLES / f"{name}.yaml").read_text())


def engine(context, store=None, data=None, **executors):
    spec = parse_spec(data or example("invoice-reminders"))
    executors.setdefault("connectors", FakeConnectors({"list_overdue": {"invoices": []}}))
    executors.setdefault("models", FakeModels({}))
    return Engine(spec, store=store or InMemoryStore(), context=context, **executors)


# --- the context itself ------------------------------------------------------------------


def test_context_is_validated_and_canonical():
    tid = uuid.uuid4()
    assert RunContext(str(tid).upper(), "u").tenant_id == str(tid)
    for bad in [
        {"tenant_id": "acme", "principal_id": "u"},
        {"tenant_id": str(tid), "principal_id": ""},
        {"tenant_id": str(tid), "principal_id": "u", "principal_kind": "admin"},
    ]:
        with pytest.raises(ContextNotValid):
            RunContext(**bad)
    assert RunContext.from_dict(ACME.as_dict()) == ACME


# --- it travels beside the data -------------------------------------------------------


def test_the_record_and_every_call_carry_the_context():
    connectors = FakeConnectors({"list_overdue": INVOICES, "send": {"id": "m_1"}})
    models = FakeModels({"draft": {"subject": "s", "body": "b"}})
    eng = engine(ACME, connectors=connectors, models=models)
    run = eng.start({"customer_id": "c_1"})
    assert run.context == ACME.as_dict()
    assert (run.tenant_id, run.principal_id) == (ACME.tenant_id, "user_alice")
    calls = [*connectors.calls, *models.calls]
    assert calls
    assert {(c.tenant_id, c.principal_id) for c in calls} == {(ACME.tenant_id, "user_alice")}
    assert all("tenant_id" not in c.input for c in calls)  # beside, never inside


def test_emit_calls_carry_the_context():
    emitter = RecordingEmitter()
    spec = parse_spec(example("order-status-follow-up"))
    eng = Engine(spec, context=ACME, emitter=emitter, new_token=lambda: "tok")
    run = eng.start({"order_id": "o_1", "priority": "express"})
    eng.signal(
        run.execution_id,
        "wait_express",
        token="tok",
        signal="order_shipped",
        payload={"carrier": "DHL"},
    )
    assert emitter.calls
    assert {c.tenant_id for c in emitter.calls} == {ACME.tenant_id}


def test_a_tenant_id_in_the_input_has_no_effect():
    data = example("invoice-reminders")
    data["contract"]["input"]["properties"]["tenant_id"] = {"type": "string"}
    connectors = FakeConnectors({"list_overdue": {"invoices": []}})
    run = engine(ACME, data=data, connectors=connectors).start(
        {"customer_id": "c_1", "tenant_id": GLOBEX.tenant_id}
    )
    assert run.tenant_id == ACME.tenant_id
    assert [c.tenant_id for c in connectors.calls] == [ACME.tenant_id]


def test_specs_cant_pass_identity_as_data():
    data = example("invoice-reminders")
    data["workflow"]["nodes"][1]["input"]["tenant_id"] = {"ref": "input.customer_id"}
    report = validate(parse_spec(data))
    assert any(i.code == "identity_in_mapping" for i in report.errors)


# --- other tenants' runs are invisible -----------------------------------------------------


def test_idempotency_keys_are_scoped_to_the_tenant():
    store = InMemoryStore()
    a1 = engine(ACME, store).start({"customer_id": "c_1"}, idempotency_key="req-42")
    a2 = engine(ACME, store).start({"customer_id": "c_1"}, idempotency_key="req-42")
    b = engine(GLOBEX, store).start({"customer_id": "c_1"}, idempotency_key="req-42")
    assert a1.execution_id == a2.execution_id
    assert b.execution_id != a1.execution_id
    assert b.tenant_id == GLOBEX.tenant_id


def test_another_tenants_run_looks_missing():
    store = InMemoryStore()
    connectors = FakeConnectors({"list_overdue": INVOICES})
    models = FakeModels({"draft": {"subject": "s", "body": "b"}})
    run = engine(ACME, store, connectors=connectors, models=models).start({"customer_id": "c"})
    pending = run.pending[0]
    other = engine(GLOBEX, store)
    with pytest.raises(ExecutionNotFound):
        other.get(run.execution_id)
    with pytest.raises(ExecutionNotFound):
        other.approve(
            run.execution_id,
            pending["instance"],
            token=pending["token"],
            decision="approved",
            approver="mallory",
            role="finance_manager",
            payload_hash=pending["payload_hash"],
        )
    with pytest.raises(ExecutionNotFound):
        other.cancel(run.execution_id)
    with pytest.raises(ExecutionNotFound):
        engine(None, store).get(run.execution_id)  # an engine with no tenant sees none
    assert engine(ACME, store).get(run.execution_id).status.value == "waiting"


def test_a_runs_file_scope_reaches_its_platform_calls_too():
    """#245: a platform step reads files, so it gets the run's scope, like a connector."""
    import copy

    data = copy.deepcopy(example("invoice-reminders"))
    data["connectors"]["docs"] = {"connector_id": "platform", "version": "1.0.0",
                                  "actions": ["files.extract_text"]}  # fmt: skip
    data["permissions"]["connector_actions"].append("docs.files.extract_text")
    first = next(n for n in data["workflow"]["nodes"] if n["type"] == "start")
    after, first["on_success"] = first["on_success"], "read"
    data["workflow"]["nodes"].append({
        "id": "read", "type": "connector", "connector": "docs", "action": "files.extract_text",
        "input": {"file": {"const": {"file_id": "fil_" + "a" * 32}}},
        "output_schema": {"type": "object"}, "on_success": after})  # fmt: skip
    scoped = RunContext(ACME.tenant_id, "user_alice", files=("fil_" + "a" * 32,))
    connectors = FakeConnectors({"read": {"text": "t"}, "list_overdue": {"invoices": []}})
    engine(scoped, connectors=connectors, data=data).start({"customer_id": "c_1"})
    read = next(c for c in connectors.calls if c.node_id == "read")
    assert read.platform is not None and read.files == ("fil_" + "a" * 32,)
