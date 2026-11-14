import json

from agent_spec.schema import SCHEMA_PATH, build_schema, render_schema


def test_checked_in_schema_matches_models():
    assert SCHEMA_PATH.exists(), "run: uv run python -m agent_spec.schema --write"
    assert SCHEMA_PATH.read_text(encoding="utf-8") == render_schema(), (
        "agent-spec.schema.json is out of date; run: uv run python -m agent_spec.schema --write"
    )


def test_schema_lists_every_node_type():
    rendered = json.dumps(build_schema())
    for node_type in (
        "StartNode",
        "EndNode",
        "TransformNode",
        "ModelNode",
        "ConnectorNode",
        "ConditionNode",
        "ParallelNode",
        "ForeachNode",
        "ApprovalNode",
        "WaitNode",
        "EmitNode",
    ):
        assert node_type in rendered
