"""Stage 1, structural (technical guide §6): schemas, names and edges resolve."""

from __future__ import annotations

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from jsonschema.exceptions import ValidationError as JsonValidationError

from ..nodes import ConnectorNode, ModelNode, ParallelNode
from ..spec import AgentSpec
from .graph import Graph, edges, node_path
from .issues import Collector, Issue, Stage


def _check_schema(c: Collector, path: str, schema: dict) -> None:
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError as exc:
        c.error("invalid_json_schema", path, f"not a valid JSON Schema: {exc.message}")


def check(spec: AgentSpec, graph: Graph) -> list[Issue]:
    c = Collector(Stage.STRUCTURAL)

    _check_schema(c, "contract.input", spec.contract.input)
    _check_schema(c, "contract.output", spec.contract.output)
    for name, schema in (("input", spec.contract.input), ("output", spec.contract.output)):
        if schema.get("type") != "object":
            c.error(
                "contract_not_object", f"contract.{name}", "must be a JSON Schema of type object"
            )

    for dup in sorted(set(graph.duplicates)):
        c.error(
            "duplicate_node_id",
            node_path(graph, dup),
            f"node ID '{dup}' is used more than once; IDs are unique across the workflow",
        )

    for scope in graph.scopes:
        for nid, node in scope.nodes.items():
            path = f"{scope.name}.{nid}"
            for edge in edges(node):
                if edge.target in scope.nodes:
                    continue
                if edge.target in graph.node:
                    c.error(
                        "edge_leaves_scope",
                        f"{path}.{edge.label}",
                        f"'{edge.target}' is in a different scope; edges cannot enter or leave a "
                        "parallel branch or foreach body",
                    )
                else:
                    c.error(
                        "unknown_edge_target", f"{path}.{edge.label}", f"no node '{edge.target}'"
                    )

            schema = getattr(node, "output_schema", None)
            if schema is not None:
                _check_schema(c, f"{path}.output_schema", schema)
            policy = getattr(node, "retry_policy", None)
            if policy is not None and policy not in spec.retry_policies:
                c.error(
                    "unknown_retry_policy", f"{path}.retry_policy", f"no retry policy '{policy}'"
                )
            if isinstance(node, ModelNode) and node.model not in spec.models:
                c.error("unknown_model", f"{path}.model", f"no model '{node.model}' in models")
            if isinstance(node, ConnectorNode):
                use = spec.connectors.get(node.connector)
                if use is None:
                    c.error(
                        "unknown_connector",
                        f"{path}.connector",
                        f"no connector '{node.connector}' in connectors",
                    )
                elif node.action not in use.actions:
                    c.error(
                        "undeclared_action",
                        f"{path}.action",
                        f"'{node.action}' is not in connectors.{node.connector}.actions",
                    )
            if isinstance(node, ParallelNode):
                ids = [b.id for b in node.branches]
                for bid in sorted({b for b in ids if ids.count(b) > 1}):
                    c.error("duplicate_branch_id", f"{path}.branches", f"branch ID '{bid}' repeats")

    test_ids = [t.id for t in spec.tests]
    for tid in sorted({t for t in test_ids if test_ids.count(t) > 1}):
        c.error("duplicate_test_id", "tests", f"test ID '{tid}' repeats")
    validator = Draft202012Validator(spec.contract.input)
    for i, test in enumerate(spec.tests):
        if test.kind.value == "negative":
            continue  # negative tests may send invalid input on purpose
        try:
            validator.validate(test.input)
        except (JsonValidationError, SchemaError) as exc:
            c.error(
                "test_input_invalid",
                f"tests[{i}].input",
                f"does not match contract.input: {exc.message}",
            )
    return c.issues
