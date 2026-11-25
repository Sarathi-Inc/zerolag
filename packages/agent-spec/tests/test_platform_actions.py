"""The built-in platform connector: catalog and validation rules (#81)."""

from pathlib import Path
from typing import Any

import pytest
import yaml

from agent_spec.catalog import PLATFORM_ACTIONS
from agent_spec.validation import validate_data

EXAMPLE = Path(__file__).resolve().parents[3] / "examples" / "policy-answers.yaml"


@pytest.fixture
def data() -> dict[str, Any]:
    return yaml.safe_load(EXAMPLE.read_text())


def node(data, node_id):
    return next(n for n in data["workflow"]["nodes"] if n["id"] == node_id)


def codes(data) -> set[str]:
    return validate_data(data).codes()


def test_the_example_is_valid(data):
    report = validate_data(data)
    assert report.ok and report.issues == [], [str(i) for i in report.issues]


def test_the_catalog_has_schemas_for_every_action():
    assert set(PLATFORM_ACTIONS) == {
        "knowledge.search", "memory.read", "memory.write", "files.extract_text",
        "files.render_pdf"}  # fmt: skip
    assert [a.name for a in PLATFORM_ACTIONS.values() if a.writes] == ["memory.write"]
    for action in PLATFORM_ACTIONS.values():
        assert action.input_schema["type"] == action.output_schema["type"] == "object"


def test_knowledge_search_needs_knowledge_configured_and_permitted(data):
    data["permissions"]["knowledge"] = "none"
    assert "knowledge_not_permitted" in codes(data)
    del data["knowledge"]
    assert "knowledge_not_configured" in codes(data)


def test_memory_reads_and_writes_need_matching_access(data):
    data["permissions"]["memory"] = "read"
    found = codes(data)
    assert "memory_not_permitted" in found  # the write
    data["permissions"]["memory"] = "none"
    assert {"memory_not_permitted"} <= codes(data)
    del data["memory"]
    assert "memory_not_configured" in codes(data)


def test_memory_writes_are_limited_to_the_policy_categories(data):
    node(data, "remember")["input"]["category"] = {"const": "medical_history"}
    assert "memory_category_not_allowed" in codes(data)


@pytest.mark.parametrize(
    ("node_id", "change", "message"),
    [
        ("search", lambda n: n["input"].pop("query"), "needs input 'query'"),
        ("search", lambda n: n["input"].update(tenant={"const": "x"}), "takes no input 'tenant'"),
        ("search", lambda n: n["input"].update(top_k={"const": 500}), "500"),
        ("remember", lambda n: n["input"].update(confidence={"const": 3}), "3"),
    ],
)
def test_inputs_are_checked_against_the_catalog(data, node_id, change, message):
    change(node(data, node_id))
    report = validate_data(data)
    assert any(i.code == "invalid_platform_input" and message in i.message for i in report.errors)


def test_unknown_actions_and_versions_are_refused(data):
    data["connectors"]["platform"]["actions"].append("memory.delete_everything")
    data["connectors"]["platform"]["version"] = "9.9.9"
    found = codes(data)
    assert {"unknown_platform_action", "unknown_catalog_version"} <= found


def test_identity_still_cant_be_passed_as_data(data):
    node(data, "search")["input"]["tenant_id"] = {"const": "someone-else"}
    assert "identity_in_mapping" in codes(data)


def test_side_effects_are_not_needed_on_platform_actions(data):
    node(data, "remember")["side_effects"] = True
    data["permissions"]["side_effects"] = True
    report = validate_data(data)
    assert report.ok
    assert "platform_side_effects" in report.codes()
