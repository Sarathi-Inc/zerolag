import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from agent_spec.cli import main
from agent_spec.validation import Severity, Stage, validate_data, validate_file

FIXTURE = Path(__file__).parent / "fixtures" / "all_node_types.yaml"


@pytest.fixture
def data() -> dict[str, Any]:
    return yaml.safe_load(FIXTURE.read_text())


def node(data: dict[str, Any], node_id: str) -> dict[str, Any]:
    """Find a node anywhere in the workflow, including branches and bodies."""

    def search(nodes):
        for n in nodes:
            if n["id"] == node_id:
                return n
            for b in n.get("branches", []):
                if found := search(b["nodes"]):
                    return found
            if "body" in n and (found := search(n["body"]["nodes"])):
                return found
        return None

    found = search(data["workflow"]["nodes"])
    assert found is not None, node_id
    return found


def codes(data: dict[str, Any]) -> set[str]:
    return validate_data(data).codes()


def test_fixture_is_valid():
    report = validate_file(FIXTURE)
    assert report.ok, [str(i) for i in report.issues]
    assert report.issues == []


def test_shape_errors_have_clean_paths(data):
    node(data, "send")["input"]["reference"] = {"ref": "tenant.id"}
    report = validate_data(data)
    assert len(report.issues) == 1
    issue = report.issues[0]
    assert issue.stage is Stage.SHAPE
    assert issue.path == "workflow.nodes[5].input.reference.ref"
    assert "unknown reference root 'tenant'" in issue.message


# --- structural --------------------------------------------------------------


def test_unknown_edge_target(data):
    node(data, "notify")["on_success"] = "nowhere"
    assert "unknown_edge_target" in codes(data)


def test_edge_cannot_leave_a_branch(data):
    node(data, "shape_profile")["on_success"] = "done"
    assert "edge_leaves_scope" in codes(data)


def test_unknown_named_entries(data):
    node(data, "list_invoices")["retry_policy"] = "aggressive"
    node(data, "draft")["model"] = "gpt"
    node(data, "send")["connector"] = "outlook"
    assert {"unknown_retry_policy", "unknown_model", "unknown_connector"} <= codes(data)


def test_undeclared_action(data):
    node(data, "send")["action"] = "messages.delete"
    assert "undeclared_action" in codes(data)


def test_invalid_output_schema(data):
    node(data, "send")["output_schema"] = {"type": "not-a-type"}
    assert "invalid_json_schema" in codes(data)


def test_duplicate_node_id_across_scopes(data):
    node(data, "shape_profile")["id"] = "send"
    node(data, "gather")["branches"][1]["entry"] = "send"
    node(data, "gather")["branches"][1]["output"] = "nodes.send.output"
    assert "duplicate_node_id" in codes(data)


def test_test_input_must_match_contract(data):
    data["tests"][0]["input"] = {"customer_id": "c_1"}
    assert "test_input_invalid" in codes(data)


# --- semantic: graph ---------------------------------------------------------


def test_unreachable_node(data):
    data["workflow"]["nodes"].append(
        {"id": "orphan", "type": "emit", "destination": "log", "payload": {}, "on_success": "done"}
    )
    assert "unreachable_node" in codes(data)


def test_cycle(data):
    node(data, "notify")["on_success"] = "route"
    assert "cycle" in codes(data)


def test_top_level_nodes_need_on_success(data):
    del node(data, "notify")["on_success"]
    assert "missing_on_success" in codes(data)


def test_no_reachable_end(data):
    for n in data["workflow"]["nodes"]:
        if n["type"] == "end":
            n["type"] = "emit"
            n["destination"] = "log"
            n["payload"] = n.pop("output")
            n["on_success"] = "start"
    assert "no_reachable_end" in codes(data)


def test_fail_fast_only_with_all_success(data):
    node(data, "gather")["join"] = "any_success"
    assert "invalid_failure_policy" in codes(data)


def test_foreach_items_must_be_array(data):
    node(data, "drafts")["items"] = "input.amount"
    assert "foreach_items_not_array" in codes(data)


def test_foreach_item_key_must_be_item_field(data):
    node(data, "drafts")["item_key"] = "input.customer_id"
    assert "invalid_item_key" in codes(data)


# --- semantic: references ----------------------------------------------------


def test_reference_to_downstream_node(data):
    node(data, "notify")["payload"]["x"] = {"ref": "nodes.done.output"}
    assert "invalid_reference" in codes(data)


def test_reference_into_a_branch_from_outside(data):
    node(data, "notify")["payload"]["x"] = {"ref": "nodes.list_invoices.output"}
    report = validate_data(data)
    assert any("not visible here" in i.message for i in report.issues)


def test_reference_to_sibling_branch(data):
    node(data, "shape_profile")["output"]["x"] = {"ref": "nodes.list_invoices.output"}
    assert "invalid_reference" in codes(data)


def test_reference_to_self(data):
    node(data, "send")["input"]["x"] = {"ref": "nodes.send.output"}
    assert "invalid_reference" in codes(data)


def test_each_outside_its_foreach(data):
    node(data, "approve")["payload"]["x"] = {"ref": "each.drafts.item"}
    assert "invalid_reference" in codes(data)


def test_error_reference_only_on_failure_path(data):
    node(data, "notify")["payload"]["e"] = {"ref": "nodes.send.error.code"}
    assert "invalid_reference" in codes(data)


def test_error_reference_on_failure_path_is_allowed(data):
    failed = node(data, "failed")
    failed["output"]["status"] = {"ref": "nodes.send.error.code"}
    report = validate_data(data)
    # possible (send may not have failed on every path into 'failed'), so optional:
    assert "optional_fills_required" in report.codes()
    assert "invalid_reference" not in report.codes()


def test_possible_reference_cannot_fill_required_field(data):
    node(data, "done")["output"]["status"] = {"ref": "input.customer_id"}
    assert validate_data(data).ok
    node(data, "done")["output"]["status"] = {"ref": "nodes.approve.output.decision"}
    assert "optional_fills_required" in codes(data)


def test_end_output_must_match_contract(data):
    done = node(data, "done")
    done["output"] = {"status": {"ref": "input.amount"}}
    assert "type_mismatch" in codes(data)
    done["output"] = {"status": {"const": 5}}
    assert "const_type_mismatch" in codes(data)
    done["output"] = {}
    assert "missing_required_field" in codes(data)


def test_reference_path_must_exist(data):
    node(data, "send")["input"]["x"] = {"ref": "input.nope"}
    assert "invalid_reference" in codes(data)


def test_condition_is_type_checked(data):
    node(data, "route")["cases"][0]["when"] = "input.amount > 1000"
    assert "invalid_condition" in codes(data)


# --- security ----------------------------------------------------------------


@pytest.mark.parametrize(
    "secret",
    [
        "AKIAABCDEFGHIJKLMNOP",
        "ghp_" + "a" * 36,
        "sk-" + "b" * 32,
        "-----BEGIN RSA PRIVATE KEY-----",
        "password: hunter2hunter2",
        "Bearer " + "c" * 40,
    ],
)
def test_embedded_secrets(data, secret):
    node(data, "draft")["instructions"] = f"Use {secret} when drafting."
    report = validate_data(data)
    hits = [i for i in report.issues if i.code == "embedded_secret"]
    assert hits and hits[0].path == "workflow.drafts.body.draft.instructions"


def test_secret_in_test_fixture(data):
    data["tests"][0]["input"]["customer_id"] = "sk-" + "d" * 30
    assert "embedded_secret" in codes(data)


def test_action_must_be_permitted(data):
    data["permissions"]["connector_actions"] = ["billing.invoices.list"]
    assert "action_not_permitted" in codes(data)


def test_unknown_permission(data):
    data["permissions"]["connector_actions"].append("gmail.messages.delete")
    assert "unknown_permission" in codes(data)


def test_approval_rule_requires_approved_path(data):
    data["approvals"].append(
        {
            "connector_action": "billing.invoices.list",
            "approver_roles": ["finance_manager"],
            "expires_after_seconds": 60,
        }
    )
    assert "approval_missing" in codes(data)


def test_rejected_path_does_not_count_as_approval(data):
    node(data, "approve")["on_rejected"] = "send"
    assert "approval_missing" in codes(data)


def test_identity_cannot_be_passed_as_data(data):
    node(data, "send")["input"]["tenant_id"] = {"const": "tenant_123"}
    assert "identity_in_mapping" in codes(data)


def test_side_effects_need_permission(data):
    data["permissions"]["side_effects"] = False
    assert "side_effects_not_permitted" in codes(data)


def test_unused_permission_is_a_warning(data):
    data["connectors"]["gmail"]["actions"].append("drafts.create")
    data["permissions"]["connector_actions"].append("gmail.drafts.create")
    report = validate_data(data)
    assert report.ok
    assert [i.code for i in report.warnings] == ["unused_permission"]
    assert report.warnings[0].severity is Severity.WARNING


def test_memory_access_needs_policy(data):
    data["permissions"]["memory"] = "read"
    assert "memory_not_configured" in codes(data)


# --- operational -------------------------------------------------------------


def test_concurrency_over_limit(data):
    data["limits"]["max_parallel_nodes"] = 1
    assert "concurrency_over_limit" in codes(data)


def test_nesting_too_deep(data):
    # Put a parallel inside the foreach body: two levels of nesting.
    body = node(data, "drafts")["body"]
    leaf = {"type": "transform", "output": {}, "output_schema": {"type": "object"}}
    body["entry"] = "fan_out"
    body["output"] = "nodes.fan_out.output"
    body["nodes"] = [
        {
            "id": "fan_out",
            "type": "parallel",
            "max_concurrency": 2,
            "join": "all_success",
            "failure_policy": "wait_all",
            "branches": [
                {
                    "id": "a",
                    "entry": "leaf_a",
                    "output": "nodes.leaf_a.output",
                    "nodes": [{"id": "leaf_a", **leaf}],
                },
                {
                    "id": "b",
                    "entry": "leaf_b",
                    "output": "nodes.leaf_b.output",
                    "nodes": [{"id": "leaf_b", **leaf}],
                },
            ],
        }
    ]
    assert validate_data(data).ok
    data["limits"]["max_nesting_depth"] = 1
    assert "nesting_too_deep" in codes(data)


def test_time_over_limit(data):
    data["limits"]["max_duration_seconds"] = 600
    assert "time_over_limit" in codes(data)


def test_tokens_over_limit(data):
    data["limits"]["max_model_tokens"] = 100
    assert "tokens_over_limit" in codes(data)


def test_foreach_budget_over_limit(data):
    data["limits"]["max_cost_credits"] = 5
    assert "budget_over_limit" in codes(data)


def test_expression_limits(data):
    data["limits"]["max_expression_length"] = 5
    data["limits"]["max_expression_depth"] = 1
    assert {"expression_too_long", "expression_too_deep"} <= codes(data)


# --- CLI ---------------------------------------------------------------------


def test_cli_valid(capsys):
    assert main(["validate", "--no-catalog", str(FIXTURE)]) == 0
    assert "valid" in capsys.readouterr().out


def test_cli_invalid_and_json(tmp_path, data, capsys):
    node(data, "notify")["on_success"] = "route"
    path = tmp_path / "broken.yaml"
    path.write_text(yaml.safe_dump(data))
    assert main(["validate", "--no-catalog", str(path), "--format", "json"]) == 1
    out = json.loads(capsys.readouterr().out)
    assert out[0]["ok"] is False
    assert "cycle" in {i["code"] for i in out[0]["issues"]}


def test_cli_strict_fails_on_warnings(tmp_path, data):
    data["connectors"]["gmail"]["actions"].append("drafts.create")
    data["permissions"]["connector_actions"].append("gmail.drafts.create")
    path = tmp_path / "warn.yaml"
    path.write_text(yaml.safe_dump(data))
    assert main(["validate", "--no-catalog", str(path)]) == 0
    assert main(["validate", "--no-catalog", str(path), "--strict"]) == 1


def test_cli_unreadable_file(tmp_path):
    path = tmp_path / "spec.txt"
    path.write_text("x")
    assert main(["validate", "--no-catalog", str(path)]) == 1


def test_required_field_without_properties_entry_is_present(data):
    # 'required' guarantees presence even when the field has no 'properties' entry.
    node(data, "send")["output_schema"] = {"type": "object", "required": ["receipt"]}
    node(data, "notify")["payload"]["receipt"] = {"ref": "nodes.send.output.receipt"}
    report = validate_data(data)
    assert "optional_reference_unchecked" not in report.codes()


# --- {list: [...]} (ADR 0004, amended in #247) -------------------------------------------


def with_list(data, items, field_schema, *, required=False, note=None):
    data["contract"]["input"]["properties"]["note"] = note or {"type": "string"}
    shape = node(data, "shape_profile")
    shape["output"]["ids"] = {"list": items}
    shape["output_schema"] = {"type": "object", "properties": {"ids": field_schema},
                              **({"required": ["ids"]} if required else {})}  # fmt: skip
    return data


STRINGS = {"type": "array", "maxItems": 3, "items": {"type": "string"}}


def test_a_list_of_references_and_constants_checks(data):
    ok = with_list(data, [{"ref": "input.customer_id"}, {"const": "c_2"}], STRINGS)
    assert codes(ok) == set()


def test_a_lists_items_are_checked_against_the_fields_item_type(data):
    ints = {**STRINGS, "items": {"type": "integer"}}
    assert "type_mismatch" in codes(with_list(data, [{"ref": "input.customer_id"}], ints))


def test_a_constant_item_is_checked(data):
    assert "const_type_mismatch" in codes(with_list(data, [{"const": 5}], STRINGS))


def test_a_list_fills_only_an_array_field(data):
    assert "type_mismatch" in codes(
        with_list(data, [{"ref": "input.customer_id"}], {"type": "string"}))  # fmt: skip


def test_a_list_is_no_longer_than_its_field_takes(data):
    items = [{"const": "a"}, {"const": "b"}]
    assert "list_too_long" in codes(with_list(data, items, {**STRINGS, "maxItems": 1}))
    assert "list_too_long" not in codes(with_list(data, items, {**STRINGS, "maxItems": 2}))


def test_only_optional_items_cant_fill_a_required_list(data):
    optional = [{"ref": "input.note"}]  # note isn't required: it may be absent
    assert "optional_fills_required" in codes(with_list(data, optional, STRINGS, required=True))
    assert "optional_fills_required" not in codes(with_list(data, optional, STRINGS))
    at_least_two = {**STRINGS, "minItems": 2}
    mixed = [{"ref": "input.note"}, {"ref": "input.customer_id"}]
    assert "optional_fills_required" in codes(with_list(data, mixed, at_least_two))
    both = [{"const": "x"}, {"ref": "input.customer_id"}]
    assert "optional_fills_required" not in codes(with_list(data, both, at_least_two))


def test_a_lists_bad_reference_is_found(data):
    bad = with_list(data, [{"ref": "nodes.nowhere.output"}], STRINGS)
    assert "invalid_reference" in codes(bad)


def test_lists_dont_nest_and_arent_empty(data):
    nested = with_list(data, [{"list": [{"const": "a"}]}], STRINGS)
    assert "invalid_mapping" in codes(nested) or "union_tag_invalid" in codes(nested)
    report = validate_data(with_list(yaml.safe_load(FIXTURE.read_text()), [], STRINGS))
    assert not report.ok and any(i.stage is Stage.SHAPE for i in report.issues)
    many = [{"const": str(i)} for i in range(51)]
    report = validate_data(with_list(yaml.safe_load(FIXTURE.read_text()), many, STRINGS))
    assert any(i.stage is Stage.SHAPE for i in report.issues)


def test_a_connector_inputs_list_is_checked_against_the_action():
    """Gmail's attachments (at most 10) and receiver (strings)."""
    from agent_spec.catalog import load_catalog

    root, GOOGLE = Path(__file__).resolve().parents[3], "https://www.googleapis.com/auth"
    spec = yaml.safe_load((root / "examples" / "weekly-report.yaml").read_text())
    catalog = load_catalog(root / "connectors" / "catalog", root / "examples" / "catalog")
    send = {"id": "send", "type": "connector", "connector": "mail", "action": "messages.send",
            "input": {"receiver": {"list": [{"const": 5}]},
                      "subject": {"const": "Weekly report"},
                      "body_type": {"const": "plain_text"}, "body": {"const": "Attached."},
                      "attachments": {"list": [{"ref": "nodes.report.output"}] * 11}},
            "output_schema": {"type": "object"}}  # fmt: skip
    scopes = [f"{GOOGLE}/gmail.send", f"{GOOGLE}/userinfo.email"]
    spec["connectors"]["mail"] = {"connector_id": "gmail", "version": "1.0.0",
                                  "actions": ["messages.send"], "scopes": scopes}  # fmt: skip
    spec["permissions"]["connector_actions"] = [
        *spec["permissions"].get("connector_actions", []), "mail.messages.send"]  # fmt: skip
    spec["workflow"]["nodes"].append(send)
    issues = [
        i for i in validate_data(spec, catalog).issues if i.path.startswith("workflow.send.input")
    ]
    messages = " | ".join(f"{i.path}: {i.message}" for i in issues)
    assert "takes at most 10" in messages, messages
    assert "receiver.list[0]" in messages, messages
