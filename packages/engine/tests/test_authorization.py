"""A run can only call connector actions that the spec and the caller both allow (acceptance #24).

The validator ties every connector node to the published spec. The engine checks again
at run time, against the spec it actually runs and the caller's grants from the trusted
context, so a tampered spec or an under-privileged caller can't reach a connector.
"""

import uuid
from pathlib import Path

import pytest
import yaml

from agent_engine import (
    ContextNotValid,
    Engine,
    FakeConnectors,
    FakeModels,
    RunContext,
    RunStatus,
    SpecNotValid,
)
from agent_spec import parse_spec
from agent_spec.catalog import load_catalog

ROOT = Path(__file__).resolve().parents[3]
TENANT = str(uuid.uuid4())
TICKET = {"ticket_id": "t_1"}


def triage():
    return yaml.safe_load((ROOT / "examples" / "support-triage.yaml").read_text())


def run(context, spec=None):
    connectors = FakeConnectors({"file_ticket": TICKET})
    models = FakeModels({"classify": {"category": "billing", "urgent": True}})
    engine = Engine(
        spec or parse_spec(triage()), models=models, connectors=connectors, context=context
    )
    record = engine.start({"customer_email": "a@example.com", "message": "My invoice is wrong"})
    return record, connectors


def ticket_error(record):
    return record.journal["file_ticket"].get("error")


def test_a_caller_holding_the_action_can_use_it():
    record, connectors = run(RunContext(TENANT, "u", connector_actions=["helpdesk.tickets.create"]))
    assert ticket_error(record) is None
    assert len(connectors.calls_for("file_ticket")) == 1


def test_an_unrestricted_caller_is_bound_by_the_spec_only():
    _, connectors = run(RunContext(TENANT, "u"))
    assert len(connectors.calls_for("file_ticket")) == 1


def test_a_caller_without_the_action_is_refused_before_the_connector_is_called():
    record, connectors = run(RunContext(TENANT, "u", connector_actions=[]))
    error = ticket_error(record)
    assert error["code"] == "not_authorized"
    assert "caller is not permitted" in error["message"]
    assert error["retryable"] is False
    assert connectors.calls_for("file_ticket") == []


def test_actions_missing_from_the_running_spec_are_refused():
    """The spec reaches the interpreter as data; an edited copy can't widen its own grants."""
    spec = parse_spec(triage())
    narrowed = spec.model_copy(
        update={"permissions": spec.permissions.model_copy(update={"connector_actions": ()})}
    )
    connectors = FakeConnectors({"file_ticket": TICKET})
    models = FakeModels({"classify": {"category": "billing", "urgent": True}})
    engine = Engine(spec, models=models, connectors=connectors, context=RunContext(TENANT, "u"))
    engine.spec = narrowed  # validated at construction, then swapped
    record = engine.start({"customer_email": "a@example.com", "message": "My invoice is wrong"})
    assert connectors.calls_for("file_ticket") == []
    assert "permissions.connector_actions" in ticket_error(record)["message"]


def test_engines_check_specs_against_the_catalog():
    catalog = load_catalog(ROOT / "examples" / "catalog")
    Engine(parse_spec(triage()), catalog=catalog)
    data = triage()
    data["connectors"]["helpdesk"]["version"] = "2.0.0"
    with pytest.raises(SpecNotValid, match="unknown_catalog_version"):
        Engine(parse_spec(data), catalog=catalog)


def test_caller_grants_are_validated_and_round_trip():
    ctx = RunContext(TENANT, "u", connector_actions=["b.x", "a.y", "a.y"])
    assert ctx.connector_actions == ("a.y", "b.x")
    assert RunContext.from_dict(ctx.as_dict()) == ctx
    assert "connector_actions" not in RunContext(TENANT, "u").as_dict()
    with pytest.raises(ContextNotValid):
        RunContext(TENANT, "u", connector_actions=["not an action"])


def test_a_refusal_takes_the_nodes_failure_path():
    record, _ = run(RunContext(TENANT, "u", connector_actions=[]))
    assert record.status is RunStatus.SUCCEEDED  # support-triage handles a failed filing
    assert record.output["ticket_filed"] is False
    assert record.output["error_code"] == "not_authorized"


def test_connection_bindings_are_validated_and_round_trip():
    cid = str(uuid.uuid4())
    ctx = RunContext(TENANT, "u", connections={"mail": cid.upper()})
    assert ctx.connections == {"mail": cid}
    assert RunContext.from_dict(ctx.as_dict()) == ctx
    for bad in [{"Mail": cid}, {"mail": "not-an-id"}]:
        with pytest.raises(ContextNotValid):
            RunContext(TENANT, "u", connections=bad)


def test_calls_carry_the_catalog_entry_and_the_bound_connection():
    cid = str(uuid.uuid4())
    connectors = FakeConnectors({"file_ticket": TICKET})
    models = FakeModels({"classify": {"category": "billing", "urgent": True}})
    ctx = RunContext(TENANT, "u", connections={"helpdesk": cid})
    engine = Engine(parse_spec(triage()), models=models, connectors=connectors, context=ctx)
    engine.start({"customer_email": "a@example.com", "message": "My invoice is wrong"})
    [ticket] = connectors.calls_for("file_ticket")
    assert (ticket.connector_id, ticket.connector_version, ticket.connection_id) == (
        "helpdesk",
        "1.0.0",
        cid,
    )
