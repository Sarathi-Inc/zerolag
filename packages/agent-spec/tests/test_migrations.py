import copy
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from agent_spec import SCHEMA_VERSION, parse_spec
from agent_spec.migrations import migrate
from agent_spec.validation import validate_data

FIXTURE = Path(__file__).parent / "fixtures" / "all_node_types.yaml"


@pytest.fixture
def current() -> dict:
    return yaml.safe_load(FIXTURE.read_text())


def as_0_1(data: dict) -> dict:
    """The fixture as a schema 0.1.0 document, with node-level max_attempts."""
    old = copy.deepcopy(data)
    old["schema_version"] = "0.1.0"
    for node in old["workflow"]["nodes"]:
        if node["type"] not in ("start", "end", "condition", "parallel", "foreach", "wait"):
            node["max_attempts"] = 1
    send = next(n for n in old["workflow"]["nodes"] if n["id"] == "send")
    send["max_attempts"] = 5  # set, but never had an effect
    gather = next(n for n in old["workflow"]["nodes"] if n["id"] == "gather")
    gather["branches"][0]["nodes"][0]["max_attempts"] = 1  # inside a branch
    return old


def test_current_version():
    assert SCHEMA_VERSION == "0.2.0"


def test_0_1_document_is_upgraded(current):
    migration = migrate(as_0_1(current))
    assert migration.upgraded
    assert migration.from_version == "0.1.0"
    assert migration.data["schema_version"] == "0.2.0"
    assert migration.data == current | {"schema_version": "0.2.0"}  # max_attempts gone everywhere


def test_only_meaningful_values_produce_notes(current):
    [note] = migrate(as_0_1(current)).notes  # max_attempts: 1 everywhere else is silent
    assert note.startswith("workflow.nodes[5].max_attempts=5 was removed")  # the `send` node


def test_parse_spec_accepts_old_documents(current):
    spec = parse_spec(as_0_1(current))
    assert spec.schema_version == "0.2.0"


def test_current_documents_reject_max_attempts(current):
    current["workflow"]["nodes"][1]["max_attempts"] = 3
    with pytest.raises(ValidationError, match="max_attempts"):
        parse_spec(current)


def test_current_documents_are_not_touched(current):
    migration = migrate(current)
    assert not migration.upgraded
    assert migration.data == current
    assert migration.data is not current  # never mutates the input


def test_unknown_versions_are_left_for_validation_to_reject(current):
    current["schema_version"] = "9.0.0"
    assert migrate(current).data["schema_version"] == "9.0.0"
    with pytest.raises(ValidationError, match="schema_version"):
        parse_spec(current)


def test_validate_warns_about_old_files(current):
    report = validate_data(as_0_1(current))
    assert report.ok
    assert [i.code for i in report.warnings] == ["schema_upgraded", "schema_upgrade_change"]
    assert "Update the file to schema_version 0.2.0" in report.warnings[0].message
