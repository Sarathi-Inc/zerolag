import copy
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from agent_spec import NODE_TYPES, AgentSpec, SpecLoadError, load_spec, parse_spec
from agent_spec.nodes import ConditionNode, ForeachNode, ParallelNode

FIXTURE = Path(__file__).parent / "fixtures" / "all_node_types.yaml"


@pytest.fixture
def data() -> dict[str, Any]:
    return yaml.safe_load(FIXTURE.read_text())


def node(data: dict[str, Any], node_id: str) -> dict[str, Any]:
    return next(n for n in data["workflow"]["nodes"] if n["id"] == node_id)


def errors(data: dict[str, Any]) -> str:
    with pytest.raises(ValidationError) as info:
        parse_spec(data)
    return str(info.value)


def test_fixture_loads_and_covers_every_node_type():
    spec = load_spec(FIXTURE)
    seen: set[str] = set()

    def walk(nodes):
        for n in nodes:
            seen.add(n.type)
            if isinstance(n, ParallelNode):
                for b in n.branches:
                    walk(b.nodes)
            elif isinstance(n, ForeachNode):
                walk(n.body.nodes)

    walk(spec.workflow.nodes)
    assert seen == set(NODE_TYPES)


def test_round_trip_is_stable(data):
    spec = parse_spec(data)
    dumped = spec.model_dump(mode="json", exclude_defaults=True)
    assert parse_spec(dumped) == spec


def test_spec_is_immutable(data):
    spec = parse_spec(data)
    with pytest.raises(ValidationError):
        spec.version = "2.0.0"  # type: ignore[misc]


def test_condition_cases_are_ordered(data):
    spec = parse_spec(data)
    route = next(n for n in spec.workflow.nodes if n.id == "route")
    assert isinstance(route, ConditionNode)
    assert [c.next for c in route.cases] == ["drafts"]
    assert route.default == "done"


# --- top level ---------------------------------------------------------------


def test_unknown_top_level_field_is_rejected(data):
    data["tenant_id"] = "tenant_123"
    assert "tenant_id" in errors(data)


def test_unknown_node_field_is_rejected(data):
    node(data, "send")["connection_id"] = "conn_123"
    assert "connection_id" in errors(data)


def test_wrong_schema_version_is_rejected(data):
    data["schema_version"] = "9.9.9"
    assert "schema_version" in errors(data)


@pytest.mark.parametrize("version", ["1", "1.0", "v1.0.0", "01.0.0"])
def test_version_must_be_semver(data, version):
    data["version"] = version
    assert "version" in errors(data)


def test_limits_are_required(data):
    del data["limits"]["max_cost_credits"]
    assert "max_cost_credits" in errors(data)


def test_exactly_one_start(data):
    data["workflow"]["nodes"].append({"id": "start_two", "type": "start", "on_success": "done"})
    assert "exactly one start" in errors(data)


def test_retry_backoff_bounds(data):
    data["retry_policies"]["default"]["max_backoff_ms"] = 10
    assert "max_backoff_ms" in errors(data)


def test_skill_hash_must_be_sha256(data):
    data["skills_used"] = [{"id": "gmail", "version": "1.0.0", "content_hash": "md5:abc"}]
    assert "content_hash" in errors(data)


# --- nodes -------------------------------------------------------------------


def test_unknown_node_type_is_rejected(data):
    data["workflow"]["nodes"].append({"id": "x", "type": "script", "code": "rm -rf /"})
    assert "script" in errors(data)


@pytest.mark.parametrize("bad_id", ["Lookup", "1st", "has-dash", "in", "loop", "a" * 64])
def test_invalid_node_ids(data, bad_id):
    node(data, "notify")["id"] = bad_id
    errors(data)


def test_bare_string_mapping_is_rejected(data):
    node(data, "send")["input"]["reference"] = "run.execution_id"
    errors(data)


def test_invalid_reference_in_mapping_is_rejected(data):
    node(data, "send")["input"]["reference"] = {"ref": "tenant.id"}
    assert "unknown reference root" in errors(data)


def test_mapping_value_cannot_be_both_ref_and_const(data):
    node(data, "send")["input"]["reference"] = {"ref": "run.execution_id", "const": "x"}
    errors(data)


def test_start_and_end_are_not_allowed_inside_branches(data):
    branch = node(data, "gather")["branches"][1]
    branch["nodes"].append({"id": "inner_end", "type": "end"})
    errors(data)


def test_parallel_needs_two_branches(data):
    gather = node(data, "gather")
    gather["branches"] = gather["branches"][:1]
    assert "branches" in errors(data)


def test_scope_entry_must_be_in_scope(data):
    node(data, "drafts")["body"]["entry"] = "send"
    assert "entry 'send'" in errors(data)


def test_condition_needs_default(data):
    del node(data, "route")["default"]
    assert "default" in errors(data)


def test_foreach_requires_bounds(data):
    d = copy.deepcopy(data)
    del node(d, "drafts")["max_items"]
    assert "max_items" in errors(d)
    del node(data, "drafts")["budget"]
    assert "budget" in errors(data)


def test_approval_requires_payload_and_roles(data):
    approve = node(data, "approve")
    approve["approver_roles"] = []
    approve["payload"] = {}
    message = errors(data)
    assert "approver_roles" in message
    assert "payload" in message


# --- loader ------------------------------------------------------------------


def test_load_spec_rejects_unknown_extension(tmp_path):
    path = tmp_path / "spec.txt"
    path.write_text("{}")
    with pytest.raises(SpecLoadError):
        load_spec(path)


def test_load_spec_rejects_non_mapping(tmp_path):
    path = tmp_path / "spec.yaml"
    path.write_text("- just\n- a list\n")
    with pytest.raises(SpecLoadError):
        load_spec(path)


def test_load_spec_reads_json(tmp_path, data):
    import json

    path = tmp_path / "spec.json"
    path.write_text(json.dumps(data))
    assert isinstance(load_spec(path), AgentSpec)
