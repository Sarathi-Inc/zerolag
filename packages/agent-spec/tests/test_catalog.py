"""The connector catalog and the validator's checks against it (ADR 0009 §1, #98)."""

import copy
from pathlib import Path

import pytest
import yaml

from agent_spec import CanonicalError
from agent_spec.catalog import (
    PLATFORM_CONNECTOR,
    Catalog,
    CatalogEntry,
    CatalogError,
    ConnectorKind,
    load_catalog,
    load_entry,
)
from agent_spec.cli import main
from agent_spec.validation import validate_data

ROOT = Path(__file__).resolve().parents[3]
EXAMPLES = ROOT / "examples"
CATALOG = load_catalog(ROOT / "connectors" / "catalog", EXAMPLES / "catalog")


def example(name):
    return yaml.safe_load((EXAMPLES / f"{name}.yaml").read_text())


def entry_data(**changes):
    data = {
        "connector_id": "tickets",
        "version": "1.0.0",
        "kind": "fake",
        "title": "Tickets",
        "auth": "api_key",
        "scopes": ["tickets.write"],
        "actions": {
            "tickets.create": {
                "description": "Open a ticket.",
                "writes": True,
                "scopes": ["tickets.write"],
                "input_schema": {"type": "object"},
            }
        },
    }
    data.update(changes)
    return data


def write_entry(root, data):
    path = root / data["connector_id"] / f"{data['version']}.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data))
    return path


def codes(data, catalog=CATALOG):
    return validate_data(data, catalog).codes()


# --- the catalog -------------------------------------------------------------------------------


def test_the_platform_connector_is_always_in_the_catalog():
    assert Catalog.builtin().get(PLATFORM_CONNECTOR, "1.0.0").kind is ConnectorKind.PLATFORM
    assert CATALOG.get(PLATFORM_CONNECTOR, "1.0.0") is not None
    assert {e.connector_id for e in CATALOG} >= {"billing", "crm", "helpdesk", "example_mail"}


def test_actions_are_named_by_their_key():
    entry = CatalogEntry.model_validate(entry_data())
    assert entry.actions["tickets.create"].name == "tickets.create"
    bad = entry_data()
    bad["actions"]["tickets.create"]["name"] = "other"
    with pytest.raises(ValueError, match="is named"):
        CatalogEntry.model_validate(bad)


@pytest.mark.parametrize(
    "change, message",
    [
        ({"input_schema": {"type": "nope"}}, "not a valid JSON Schema"),
        ({"writes": False, "requires_approval": True}, "only write actions"),
        ({"scopes": ["admin"]}, "scopes not declared"),
    ],
)
def test_invalid_actions_are_rejected(change, message):
    data = entry_data()
    data["actions"]["tickets.create"].update(change)
    with pytest.raises(ValueError, match=message):
        CatalogEntry.model_validate(data)


def test_pieces_and_mcp_tools_name_what_runs_them():
    with pytest.raises(ValueError, match="needs a source"):
        CatalogEntry.model_validate(entry_data(kind="piece", egress=["api.tickets.example"]))
    with pytest.raises(ValueError, match="without a binding"):
        CatalogEntry.model_validate(entry_data(kind="mcp", source="tickets-mcp"))
    data = entry_data(
        kind="piece", source="@activepieces/piece-tickets", egress=["api.tickets.example"]
    )
    data["actions"]["tickets.create"]["binding"] = "create_ticket"
    assert CatalogEntry.model_validate(data).kind is ConnectorKind.PIECE


def test_pieces_declare_the_hosts_they_reach():
    data = entry_data(kind="piece", source="@activepieces/piece-tickets")
    data["actions"]["tickets.create"]["binding"] = "create_ticket"
    with pytest.raises(ValueError, match="needs its egress hosts"):
        CatalogEntry.model_validate(data)
    for bad in ["https://api.example.com", "api.example.com/x", "*", "10.0.0.1", "localhost"]:
        with pytest.raises(ValueError, match="isn't a host name"):
            CatalogEntry.model_validate({**data, "egress": [bad]})
    ok = CatalogEntry.model_validate({**data, "egress": ["api.example.com", "*.slack.com"]})
    assert ok.egress == ("api.example.com", "*.slack.com")


def test_files_are_named_after_their_entry(tmp_path):
    good = write_entry(tmp_path, entry_data())
    assert load_entry(good).key == ("tickets", "1.0.0")
    moved = tmp_path / "tickets" / "2.0.0.yaml"
    moved.write_text(good.read_text())
    with pytest.raises(CatalogError, match=r"the file must be tickets/1\.0\.0\.yaml"):
        load_entry(moved)


def test_bad_files_name_the_file_and_field(tmp_path):
    path = write_entry(tmp_path, entry_data(auth="password"))
    with pytest.raises(CatalogError, match=r"tickets/1\.0\.0\.yaml: auth"):
        load_catalog(tmp_path)
    with pytest.raises(CatalogError, match="not a catalog directory"):
        load_catalog(tmp_path / "missing")
    path.write_text("{")
    with pytest.raises(CatalogError):
        load_catalog(tmp_path)


def test_the_platform_connector_cant_be_redefined(tmp_path):
    write_entry(tmp_path, entry_data(connector_id="platform", kind="platform"))
    with pytest.raises(CatalogError, match="built in"):
        load_catalog(tmp_path)


def test_conflicting_definitions_are_refused(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    write_entry(a, entry_data())
    write_entry(b, entry_data(title="Something else"))
    with pytest.raises(CatalogError, match="defined twice"):
        load_catalog(a, b)
    write_entry(b, entry_data())
    assert len(load_catalog(a, b)) == 2  # the same entry twice is fine (plus platform)


# --- the validator against the catalog -------------------------------------------------------


@pytest.mark.parametrize("name", ["invoice-reminders", "support-triage", "account-brief"])
def test_examples_match_their_catalog_entries(name):
    assert validate_data(example(name), CATALOG).issues == []


def test_without_a_catalog_only_the_platform_connector_is_checked():
    data = example("support-triage")
    data["connectors"]["helpdesk"]["connector_id"] = "nowhere"
    assert "unknown_connector" not in codes(data, None)
    assert "unknown_connector" in codes(data)


def test_unknown_versions_list_the_known_ones():
    data = example("support-triage")
    data["connectors"]["helpdesk"]["version"] = "9.9.9"
    report = validate_data(data, CATALOG)
    [issue] = [i for i in report.issues if i.code == "unknown_catalog_version"]
    assert "it has 1.0.0" in issue.message


def test_actions_must_exist_in_the_entry():
    data = example("support-triage")
    data["connectors"]["helpdesk"]["actions"].append("tickets.delete")
    data["permissions"]["connector_actions"].append("helpdesk.tickets.delete")
    assert "unknown_catalog_action" in codes(data)


def test_scopes_are_checked_both_ways():
    data = example("support-triage")
    data["connectors"]["helpdesk"]["scopes"] = ["tickets.write", "tickets.admin"]
    assert "unknown_scope" in codes(data)
    data["connectors"]["helpdesk"]["scopes"] = []
    assert "scope_missing" in codes(data)


def test_actions_the_catalog_says_need_approval_need_a_rule():
    data = example("invoice-reminders")
    data["approvals"] = []
    assert "approval_rule_missing" in codes(data)


def node(data, node_id):
    return next(n for n in data["workflow"]["nodes"] if n["id"] == node_id)


def test_node_input_is_checked_against_the_action_schema():
    data = example("support-triage")
    ticket = node(data, "file_ticket")
    ticket["input"]["priority"] = {"const": "whenever"}
    assert "invalid_connector_input" in codes(data)
    ticket = copy.deepcopy(example("support-triage"))
    node(ticket, "file_ticket")["input"]["cc"] = {"const": "x@example.com"}
    assert "invalid_connector_input" in codes(ticket)
    missing = example("support-triage")
    del node(missing, "file_ticket")["input"]["body"]
    assert "invalid_connector_input" in codes(missing)


def test_writes_must_declare_side_effects():
    data = example("support-triage")
    node(data, "file_ticket")["side_effects"] = False
    assert "side_effects_undeclared" in codes(data)


def test_reads_with_side_effects_are_flagged():
    data = example("account-brief")
    data["permissions"]["side_effects"] = True
    branch_nodes = [
        n for p in data["workflow"]["nodes"] for b in p.get("branches", []) for n in b["nodes"]
    ]
    next(n for n in branch_nodes if n["id"] == "get_account")["side_effects"] = True
    report = validate_data(data, CATALOG)
    assert "side_effects_on_read" in {i.code for i in report.warnings}


def test_retrying_a_write_without_idempotency_is_flagged():
    data = example("support-triage")
    node(data, "file_ticket")["retry_policy"] = "transient"
    assert "retried_write_not_idempotent" not in codes(data)  # helpdesk is idempotent
    catalog = CATALOG
    entry = catalog.get("helpdesk", "1.0.0")
    action = entry.actions["tickets.create"].model_copy(update={"idempotent": False})
    entry = entry.model_copy(update={"actions": {"tickets.create": action}})
    others = [e for e in catalog if e.connector_id not in ("helpdesk", PLATFORM_CONNECTOR)]
    report = validate_data(data, Catalog([*others, entry]))
    assert "retried_write_not_idempotent" in {i.code for i in report.warnings}


# --- the CLI ---------------------------------------------------------------------------------


def test_cli_validates_against_the_given_catalogs(capsys):
    spec = str(EXAMPLES / "invoice-reminders.yaml")
    assert main(["validate", spec, "--catalog", str(EXAMPLES / "catalog"), "--strict"]) == 0
    assert main(["validate", spec, "--catalog", str(ROOT / "connectors" / "catalog")]) == 1
    assert "unknown_connector" in capsys.readouterr().out


def test_cli_reads_the_catalog_from_the_environment(monkeypatch, tmp_path, capsys):
    spec = str(EXAMPLES / "invoice-reminders.yaml")
    monkeypatch.chdir(tmp_path)  # no connectors/catalog here
    assert main(["validate", spec]) == 0
    assert "only the platform connector" in capsys.readouterr().err
    monkeypatch.setenv("AGENT_BUILDER_CATALOG", str(EXAMPLES / "catalog"))
    assert main(["validate", spec, "--strict"]) == 0


def test_cli_refuses_a_broken_catalog(tmp_path, capsys):
    write_entry(tmp_path, entry_data(auth="password"))
    spec = str(EXAMPLES / "invoice-reminders.yaml")
    with pytest.raises(SystemExit) as exc:
        main(["validate", spec, "--catalog", str(tmp_path)])
    assert exc.value.code == 2
    assert "auth" in capsys.readouterr().err


def test_cli_lists_the_catalog(capsys):
    assert main(["catalog", str(EXAMPLES / "catalog")]) == 0
    out = capsys.readouterr().out
    assert "example_mail@2.0.0" in out and "platform@1.0.0" in out


def test_retrying_errors_that_never_succeed_is_refused():
    data = example("support-triage")
    data["retry_policies"]["transient"]["retryable_errors"] = ["rate_limited", "not_authenticated"]
    report = validate_data(data, CATALOG)
    assert "permanent_error_retried" in {i.code for i in report.errors}


def test_connector_error_overrides_are_validated():
    data = entry_data(errors=[{"status": 400, "contains": "API key", "code": "not_authenticated"}])
    assert CatalogEntry.model_validate(data).errors[0].code.value == "not_authenticated"
    for bad in [
        {"status": 200, "contains": "x", "code": "invalid_input"},
        {"status": 400, "contains": "x", "code": "nope"},
    ]:
        with pytest.raises(ValueError):
            CatalogEntry.model_validate(entry_data(errors=[bad]))


def test_an_override_without_a_status_matches_on_the_message_alone():
    entry = CatalogEntry.model_validate(
        entry_data(
            errors=[
                {"status": 400, "contains": "API key is invalid", "code": "not_authenticated"},
                {"contains": "An API error occurred: missing_scope", "code": "not_authorized"},
                {"contains": "An API error occurred: ", "code": "connector_error"},
            ]
        )
    )
    default = CanonicalError.INVALID_INPUT
    assert entry.error_code(400, "API key is invalid", default).value == "not_authenticated"
    assert entry.error_code(401, "API key is invalid", default) is default  # status differs
    # Without a status: the first rule whose text matches, in order.
    missing = "An API error occurred: missing_scope"
    assert entry.error_code(None, missing, default).value == "not_authorized"
    assert entry.error_code(None, "An API error occurred: x", default).value == "connector_error"
    assert entry.error_rule(None, "socket hang up") is None
