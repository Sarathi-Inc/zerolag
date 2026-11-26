"""Stage 2, semantic (technical guide §6): the graph is sound and data flows type-check."""

from __future__ import annotations

from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from jsonschema.exceptions import ValidationError as JsonValidationError

from ..nodes import (
    ApprovalNode,
    ConditionNode,
    Const,
    EmitNode,
    EndNode,
    FailurePolicy,
    ForeachNode,
    JoinPolicy,
    ListValue,
    Mapping,
    ParallelNode,
    StartNode,
    TransformNode,
)
from ..spec import AgentSpec
from ..triggers import TriggerConst, known_timezone
from .cel import check_expression
from .graph import Graph, ScopeInfo
from .issues import Collector, Issue, Stage
from .references import Point, ReferenceProblem, References
from .schemas import Schema, compatible, json_types


def check(spec: AgentSpec, graph: Graph, refs: References) -> list[Issue]:
    c = Collector(Stage.SEMANTIC)
    for scope in graph.scopes:
        _graph_shape(c, scope, is_root=scope is graph.root)
        for nid, node in scope.nodes.items():
            path = f"{scope.name}.{nid}"
            point = Point(scope, nid)
            _node_rules(c, spec, refs, scope, node, path, point)
        if scope.output is not None:
            _, problems = refs.scope_output(scope)
            for p in problems:
                c.error("invalid_scope_output", f"{scope.name}.output", p)
    _triggers(c, spec)
    _files(c, spec)
    _chat(c, spec, graph)
    return c.issues


# --- chat (ADR 0020 §1) ----------------------------------------------------------------


def _string_property(schema: dict[str, Any], name: str) -> bool:
    prop = (schema.get("properties") or {}).get(name)
    return (isinstance(prop, dict) and prop.get("type") == "string"
            and name in (schema.get("required") or []))  # fmt: skip


def _chat(c: Collector, spec: AgentSpec, graph: Graph) -> None:
    """A chat agent's contract is fixed: {message} in, {reply} out; its reply node is a
    model node whose output is {reply: string}, the one whose answer streams."""
    from ..nodes import ModelNode
    from ..spec import MAX_MESSAGE_CHARACTERS

    chat = spec.chat
    if chat is None:
        return
    inp = spec.contract.input
    if not _string_property(inp, "message"):
        c.error("chat_contract", "contract.input",
                "a chat agent's input has a required string `message`")  # fmt: skip
    else:
        limit = inp["properties"]["message"].get("maxLength")
        if not isinstance(limit, int) or limit > MAX_MESSAGE_CHARACTERS:
            c.error("chat_contract", "contract.input.properties.message",
                    f"a message's maxLength is at most {MAX_MESSAGE_CHARACTERS}")  # fmt: skip
    if not _string_property(spec.contract.output, "reply"):
        c.error("chat_contract", "contract.output",
                "a chat agent's output has a required string `reply`")  # fmt: skip
    node = None
    for scope in graph.scopes:
        node = node or scope.nodes.get(chat.reply)
    if not isinstance(node, ModelNode):
        c.error("chat_reply_node", "chat.reply", f"'{chat.reply}' isn't a model node")
    elif not _string_property(node.output_schema or {}, "reply"):
        c.error("chat_reply_node", "chat.reply",
                f"'{chat.reply}'s output_schema has a required string `reply`")  # fmt: skip
    if spec.triggers:
        c.error("chat_triggers", "triggers",
                "a chat agent answers messages: it has no triggers")  # fmt: skip


# --- files (ADR 0019 §2) ---------------------------------------------------------------


def _files(c: Collector, spec: AgentSpec) -> None:
    """A contract's files: objects (references), of types the platform takes."""
    from ..files import MEDIA_TYPES

    for side in ("input", "output"):
        schema = getattr(spec.contract, side)
        for name, prop in (schema.get("properties") or {}).items():
            if not isinstance(prop, dict):
                continue
            file = prop if prop.get("format") == "file" else None
            if prop.get("type") == "array" and (prop.get("items") or {}).get("format") == "file":
                file = prop["items"]
            if file is None:
                continue
            path = f"contract.{side}.properties.{name}"
            if file.get("type", "object") != "object":
                c.error("invalid_file", path, "a file is a reference: type object")
            types = file.get("x-media-types") or (
                [file["contentMediaType"]] if file.get("contentMediaType") else []
            )
            unknown = sorted(set(types) - MEDIA_TYPES)
            if unknown:
                c.error("invalid_file", path,
                        f"the platform doesn't take {', '.join(unknown)}")  # fmt: skip
            limit = file.get("x-max-bytes")
            if limit is not None and (not isinstance(limit, int) or limit <= 0):
                c.error("invalid_file", path, "x-max-bytes is a positive number of bytes")


# --- triggers (ADR 0018) -------------------------------------------------------

# The JSON type of each value a firing provides.
_PROVIDED_TYPES: dict[str, Schema] = {
    "scheduled_at": {"type": "string"},
    "previous_at": {"type": ["string", "null"]},  # null: its first firing
    "message": {"type": "object"},
    "message.labels": {"type": "array"},
}


def _triggers(c: Collector, spec: AgentSpec) -> None:
    """Each trigger's input mapping makes a valid run input, as far as can be told
    before it fires (the run's admission checks the whole input again)."""
    contract = spec.contract.input
    properties = contract.get("properties") or {}
    closed = contract.get("additionalProperties") is False
    for name, trigger in spec.triggers.items():
        path = f"triggers.{name}"
        for key, value in trigger.input.items():
            target = properties.get(key)
            if target is None:
                if closed:
                    c.error("unknown_trigger_input", f"{path}.input.{key}",
                            f"the agent's input has no property '{key}'")  # fmt: skip
                continue
            if isinstance(value, TriggerConst):
                try:
                    Draft202012Validator(target).validate(value.const)
                except JsonValidationError as exc:
                    c.error("invalid_trigger_input", f"{path}.input.{key}", exc.message)
                except SchemaError:
                    pass  # the contract's own schema is reported elsewhere
                continue
            field = value.ref.removeprefix("trigger.")
            provided = _PROVIDED_TYPES.get(field, {"type": "string"})
            if not compatible(provided, target):
                c.error(
                    "invalid_trigger_input",
                    f"{path}.input.{key}",
                    f"{value.ref} is {json_types(provided)}, but '{key}' takes "
                    f"{json_types(target)}",
                )
        missing = sorted(set(contract.get("required") or []) - set(trigger.input))
        if missing:
            c.error("trigger_input_incomplete", f"{path}.input",
                    f"the agent's input needs {', '.join(missing)}: map them")  # fmt: skip
        zone = trigger.schedule.timezone if trigger.schedule is not None else "UTC"
        if not known_timezone(zone):
            c.error("unknown_timezone", f"{path}.schedule.timezone",
                    f"'{zone}' isn't an IANA time zone (e.g. Asia/Kolkata)")  # fmt: skip
        if trigger.gmail is not None:
            use = spec.connectors.get(trigger.gmail.connector)
            if use is None or use.connector_id != "gmail":
                c.error(
                    "invalid_trigger_connector",
                    f"{path}.gmail.connector",
                    f"'{trigger.gmail.connector}' isn't one of the agent's gmail connectors",
                )


# --- graph shape -------------------------------------------------------------


def _graph_shape(c: Collector, scope: ScopeInfo, is_root: bool) -> None:
    reachable = scope.reachable_from(scope.entry)
    for nid in scope.nodes:
        if nid not in reachable:
            c.error("unreachable_node", f"{scope.name}.{nid}", f"'{nid}' can never run")

    cycle = _find_cycle(scope)
    if cycle:
        c.error(
            "cycle",
            f"{scope.name}.{cycle[0]}",
            "workflows must be acyclic; loop with a bounded foreach instead: " + " -> ".join(cycle),
        )

    if not is_root:
        return
    ends = [nid for nid in reachable if isinstance(scope.nodes[nid], EndNode)]
    if not ends:
        c.error("no_reachable_end", scope.name, "no end node is reachable from start")
    for nid, node in scope.nodes.items():
        if isinstance(node, EndNode | ConditionNode | StartNode):
            continue
        if getattr(node, "on_success", None) is None:
            c.error(
                "missing_on_success",
                f"{scope.name}.{nid}",
                "top-level nodes need on_success; only nodes inside a branch or foreach body "
                "may end their scope (ADR 0002)",
            )


def _find_cycle(scope: ScopeInfo) -> list[str] | None:
    WHITE, GREY, BLACK = 0, 1, 2
    color = dict.fromkeys(scope.nodes, WHITE)
    stack: list[str] = []

    def visit(n: str) -> list[str] | None:
        color[n] = GREY
        stack.append(n)
        for t in scope.succ(n):
            if color[t] == GREY:
                return [*stack[stack.index(t) :], t]
            if color[t] == WHITE and (found := visit(t)):
                return found
        stack.pop()
        color[n] = BLACK
        return None

    for n in scope.nodes:
        if color[n] == WHITE and (found := visit(n)):
            return found
    return None


# --- per-node rules ----------------------------------------------------------


def _node_rules(
    c: Collector,
    spec: AgentSpec,
    refs: References,
    scope: ScopeInfo,
    node: Any,
    path: str,
    point: Point,
) -> None:
    if isinstance(node, ParallelNode):
        if (
            node.failure_policy is FailurePolicy.FAIL_FAST
            and node.join is not JoinPolicy.ALL_SUCCESS
        ):
            c.error(
                "invalid_failure_policy",
                f"{path}.failure_policy",
                f"fail_fast is only valid with join all_success, not {node.join.value} (ADR 0002)",
            )

    if isinstance(node, ForeachNode):
        _foreach(c, refs, scope, node, path, point)

    if isinstance(node, ConditionNode):
        for i, case in enumerate(node.cases):

            def resolve(text: str, _p: Point = point):
                return refs.resolve(text, _p)

            for message in check_expression(case.when, resolve):
                c.error("invalid_condition", f"{path}.cases[{i}].when", message)

    target_schema: Schema | None = None
    mapping: Mapping | None = None
    field = ""
    if isinstance(node, EndNode):
        mapping, field, target_schema = node.output, "output", spec.contract.output
    elif isinstance(node, TransformNode):
        mapping, field, target_schema = node.output, "output", node.output_schema
    elif isinstance(node, ApprovalNode | EmitNode):
        mapping, field = node.payload, "payload"
    elif hasattr(node, "input"):
        mapping, field = node.input, "input"  # type: ignore[attr-defined]
    if mapping is not None:
        _mapping(c, refs, mapping, f"{path}.{field}", point, target_schema)


def _foreach(
    c: Collector, refs: References, scope: ScopeInfo, node: ForeachNode, path: str, point: Point
) -> None:
    try:
        items = refs.resolve(node.items, point)
        types = json_types(items.schema)
        if types is not None and "array" not in types:
            c.error("foreach_items_not_array", f"{path}.items", f"{node.items} is not an array")
        if items.absent_after:
            c.error(
                "foreach_items_optional", f"{path}.items", f"{node.items} may be absent or not run"
            )
        declared = items.schema.get("maxItems")
        if isinstance(declared, int) and declared > node.max_items:
            c.warning(
                "foreach_may_exceed_max_items",
                f"{path}.max_items",
                f"{node.items} allows up to {declared} items but max_items is {node.max_items}; "
                "larger inputs will fail with limit_reached",
            )
    except ReferenceProblem as exc:
        c.error("invalid_reference", f"{path}.items", str(exc))

    if not node.item_key.startswith(f"each.{node.id}.item"):
        c.error("invalid_item_key", f"{path}.item_key", f"must be a field of each.{node.id}.item")
    body = next((s for s in scope.children if s.container is node), None)
    if body is not None:
        try:
            key = refs.resolve(node.item_key, Point(body, body.entry))
            if key.absent_after:
                c.error("invalid_item_key", f"{path}.item_key", "the item key must always exist")
        except ReferenceProblem as exc:
            c.error("invalid_item_key", f"{path}.item_key", str(exc))


def _mapping(
    c: Collector,
    refs: References,
    mapping: Mapping,
    path: str,
    point: Point,
    target: Schema | None,
) -> None:
    props: dict[str, Schema] = (target or {}).get("properties", {})
    required: list[str] = (target or {}).get("required", [])
    closed = (target or {}).get("additionalProperties", True) is False

    if target is not None:
        for name in required:
            if name not in mapping:
                c.error("missing_required_field", path, f"required field '{name}' is not mapped")

    for key, value in mapping.items():
        fpath = f"{path}.{key}"
        if target is not None and closed and key not in props:
            c.error("unknown_field", fpath, f"'{key}' is not a property of the target schema")
            continue
        field_schema = props.get(key)
        if isinstance(value, ListValue):
            _list(c, refs, value, fpath, point, field_schema, key in required)
            continue
        if isinstance(value, Const):
            if field_schema is not None:
                try:
                    Draft202012Validator(field_schema).validate(value.const)
                except (JsonValidationError, SchemaError) as exc:
                    c.error("const_type_mismatch", fpath, f"constant does not match: {exc.message}")
            continue
        try:
            resolved = refs.resolve(value.ref, point)
        except ReferenceProblem as exc:
            c.error("invalid_reference", fpath, str(exc))
            continue
        if resolved.absent_after:
            if target is None:
                c.warning(
                    "optional_reference_unchecked",
                    fpath,
                    f"{value.ref} may be absent; make sure the receiving field is optional",
                )
            elif key in required:
                c.error(
                    "optional_fills_required",
                    fpath,
                    f"{value.ref} may be absent but '{key}' is required (ADR 0004)",
                )
        if field_schema is not None and not compatible(resolved.schema, field_schema):
            c.error(
                "type_mismatch",
                fpath,
                f"{value.ref} has type {sorted(json_types(resolved.schema) or [])} but "
                f"'{key}' expects {sorted(json_types(field_schema) or [])}",
            )


def _list(
    c: Collector,
    refs: References,
    value: ListValue,
    path: str,
    point: Point,
    schema: Schema | None,
    required: bool,
) -> None:
    """A `{list: [...]}` (ADR 0004, amended in #247): an array field, each item of its item
    type, no longer than it takes; and long enough with only the items always there."""
    schema = schema or {}
    types = json_types(schema)
    if types is not None and "array" not in types:
        c.error("type_mismatch", path, f"a list fills only an array field, not {sorted(types)}")
        return
    items: Schema = schema.get("items") if isinstance(schema.get("items"), dict) else {}
    most, least = schema.get("maxItems"), schema.get("minItems")
    if isinstance(most, int) and len(value.list) > most:
        c.error("list_too_long", path, f"{len(value.list)} items, but it takes at most {most}")
    always = 0
    for i, item in enumerate(value.list):
        ipath = f"{path}.list[{i}]"
        if isinstance(item, Const):
            always += 1
            if items:
                try:
                    Draft202012Validator(items).validate(item.const)
                except (JsonValidationError, SchemaError) as exc:
                    c.error("const_type_mismatch", ipath, f"constant does not match: {exc.message}")
            continue
        try:
            resolved = refs.resolve(item.ref, point)
        except ReferenceProblem as exc:
            c.error("invalid_reference", ipath, str(exc))
            continue
        if not resolved.absent_after:
            always += 1
        if items and not compatible(resolved.schema, items):
            c.error(
                "type_mismatch",
                ipath,
                f"{item.ref} has type {sorted(json_types(resolved.schema) or [])} but "
                f"the list's items are {sorted(json_types(items) or [])}",
            )
    need = max(least if isinstance(least, int) else 0, 1 if required else 0)
    if always < need:
        c.error(
            "optional_fills_required",
            path,
            f"only {always} of its items are always there, but it needs at least {need} (ADR 0004)",
        )
