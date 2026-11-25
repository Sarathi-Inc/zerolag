"""Reference visibility and typing (ADR 0004).

A reference is checked at a *point*: a node in a scope, or the successful end of
a node (`after=True`), which is how a branch or body `output` is checked.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from ..nodes import (
    ApprovalNode,
    ConnectorNode,
    ForeachNode,
    JoinPolicy,
    ModelNode,
    ParallelNode,
    TransformNode,
    WaitNode,
)
from ..refs import InvalidReferenceError, Root, parse_reference
from ..spec import AgentSpec
from .graph import Graph, ScopeInfo
from .schemas import (
    ANY,
    APPROVAL_OUTPUT_SCHEMA,
    ERROR_SCHEMA,
    PathError,
    Resolved,
    Schema,
    object_schema,
    walk,
)

_NODE_PRESENCE = re.compile(r"^nodes\.([a-z][a-z0-9_]*)$")

# What a chat agent's run gets as `conversation` (ADR 0020 §2): untrusted, like any data.
CONVERSATION_SCHEMA: dict = {
    "type": "object",
    "required": ["id", "history"],
    "properties": {
        "id": {"type": "string"},
        "history": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["role", "text", "at"],
                "properties": {
                    "role": {"type": "string", "enum": ["user", "agent"]},
                    "text": {"type": "string"},
                    "at": {"type": "string"},
                },
            },
        },
    },
}


class ReferenceProblem(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class Point:
    scope: ScopeInfo
    node: str
    after: bool = False  # the node has completed successfully


class References:
    def __init__(self, spec: AgentSpec, graph: Graph) -> None:
        self.spec = spec
        self.graph = graph
        self._outputs: dict[str, Schema | None] = {}
        self._computing: set[str] = set()

    # --- public ------------------------------------------------------------

    def resolve(self, text: str, point: Point) -> Resolved:
        """Check that `text` is visible at `point` and return its type."""
        if m := _NODE_PRESENCE.match(text):  # has(nodes.x): is x present?
            self._visibility(m.group(1), "output", point, allow_no_output=True)
            return Resolved(ANY)
        try:
            ref = parse_reference(text)
        except InvalidReferenceError as exc:
            raise ReferenceProblem(str(exc)) from None
        segs = ref.segments
        try:
            if ref.root is Root.INPUT:
                return walk(self.spec.contract.input, segs)
            if ref.root is Root.RUN:
                return Resolved({"type": "string"})
            if ref.root is Root.CONVERSATION:
                if self.spec.chat is None:
                    raise ReferenceProblem(
                        "only a chat agent (a `chat` section) has a conversation"
                    )
                return walk(CONVERSATION_SCHEMA, segs)
            if ref.root is Root.EACH:
                return self._each(ref.node_id or "", segs, point)
            node_id = ref.node_id or ""
            part = segs[1].name  # type: ignore[union-attr]
            optional = self._visibility(node_id, part, point)
            schema = ERROR_SCHEMA if part == "error" else (self.output_schema(node_id) or ANY)
            inner = walk(schema, segs[2:])
        except PathError as exc:
            raise ReferenceProblem(f"{text}: {exc}") from None
        absent = inner.absent_after + 2 if inner.absent_after else 0
        null = inner.null_after + 2 if inner.null_after else 0
        if optional:
            absent = max(absent, 1)
        return Resolved(inner.schema, absent, null)

    def output_schema(self, node_id: str) -> Schema | None:
        """The output schema of a node, or None if the node has no output."""
        if node_id in self._outputs:
            return self._outputs[node_id]
        if node_id in self._computing:
            return ANY
        self._computing.add(node_id)
        try:
            result = self._compute_output(node_id)
        finally:
            self._computing.discard(node_id)
        self._outputs[node_id] = result
        return result

    def scope_output(self, scope: ScopeInfo) -> tuple[Schema, list[str]]:
        """Resolve a branch/body `output` at every terminal. Returns (schema, problems)."""
        problems: list[str] = []
        schema: Schema | None = None
        if scope.output is None:
            return ANY, problems
        terminals = scope.terminals() or [scope.entry]
        for t in terminals:
            try:
                r = self.resolve(scope.output, Point(scope, t, after=True))
            except ReferenceProblem as exc:
                problems.append(f"at the end of '{t}': {exc}")
                continue
            if r.absent_after:
                problems.append(
                    f"at the end of '{t}', {scope.output} may be absent; "
                    "a scope output must always be present"
                )
            schema = r.schema if schema is None else (schema if schema == r.schema else ANY)
        return (schema if schema is not None else ANY), list(dict.fromkeys(problems))

    # --- visibility --------------------------------------------------------

    def _visibility(
        self, node_id: str, part: str, point: Point, allow_no_output: bool = False
    ) -> bool:
        """Raise if not visible; return True if only *possibly* visible (optional)."""
        if node_id not in self.graph.node:
            raise ReferenceProblem(f"there is no node '{node_id}'")
        current: Point | None = point
        while current is not None:
            scope = current.scope
            if node_id in scope.nodes:
                return self._in_scope(node_id, part, current, allow_no_output)
            container = scope.container
            current = (
                Point(scope.parent, container.id) if scope.parent and container else None  # type: ignore[attr-defined]
            )
        owner = self.graph.scope_of(node_id)
        where = owner.name if owner else "another scope"
        raise ReferenceProblem(
            f"'{node_id}' is inside {where} and is not visible here; use the output of the "
            "parallel or foreach node instead (ADR 0004)"
        )

    def _in_scope(self, x: str, part: str, point: Point, allow_no_output: bool) -> bool:
        scope, n = point.scope, point.node
        succ = scope.succ(x, "success")
        fail = scope.succ(x, "failure")
        if x == n and not point.after:
            raise ReferenceProblem(f"node '{x}' cannot reference itself")
        if part == "error":
            if x == n:
                raise ReferenceProblem(f"nodes.{x}.error is not visible after {x} succeeded")
            guaranteed = scope.dominates(x, n) and not any(scope.reaches(s, n) for s in succ)
            possible = any(scope.reaches(f, n) for f in fail)
            if not (guaranteed or possible):
                raise ReferenceProblem(
                    f"nodes.{x}.error is only visible on the path through {x}'s failure edge"
                )
            return not guaranteed
        if not allow_no_output and self.output_schema(x) is None:
            raise ReferenceProblem(f"node '{x}' has no output")
        if x == n:  # after=True: the node itself has just completed
            return False
        guaranteed = scope.dominates(x, n) and not any(scope.reaches(f, n) for f in fail)
        possible = any(scope.reaches(s, n) for s in succ)
        if not (guaranteed or possible):
            raise ReferenceProblem(f"'{x}' does not run before this point")
        return not guaranteed

    def _each(self, foreach_id: str, segs: tuple[Any, ...], point: Point) -> Resolved:
        for scope in point.scope.ancestors():
            container = scope.container
            if isinstance(container, ForeachNode) and container.id == foreach_id:
                parent = scope.parent
                if segs[1].name == "index":
                    return Resolved({"type": "integer", "minimum": 0})
                items = ANY
                if parent is not None:
                    try:
                        r = self.resolve(container.items, Point(parent, container.id))
                        candidate = r.schema.get("items", ANY)
                        items = candidate if isinstance(candidate, dict) else ANY
                    except ReferenceProblem:
                        items = ANY
                return walk(items, segs[2:])
        raise ReferenceProblem(
            f"each.{foreach_id} is only visible inside the body of foreach '{foreach_id}'"
        )

    # --- outputs -----------------------------------------------------------

    def _compute_output(self, node_id: str) -> Schema | None:
        node = self.graph.node.get(node_id)
        if isinstance(node, TransformNode | ModelNode | ConnectorNode):
            return node.output_schema
        if isinstance(node, WaitNode):
            return node.output_schema or ANY
        if isinstance(node, ApprovalNode):
            return APPROVAL_OUTPUT_SCHEMA
        if isinstance(node, ForeachNode):
            body = self._child_scope(node.id, "body")
            items = self.scope_output(body)[0] if body else ANY
            return {"type": "array", "items": items, "maxItems": node.max_items}
        if isinstance(node, ParallelNode):
            outputs: dict[str, Schema] = {}
            for b in node.branches:
                scope = self._child_scope(node.id, b.id)
                outputs[b.id] = self.scope_output(scope)[0] if scope else ANY
            ids = [b.id for b in node.branches]
            if node.join is JoinPolicy.ALL_SUCCESS:
                return object_schema({"branches": object_schema(outputs)})
            if node.join is JoinPolicy.ANY_SUCCESS:
                return object_schema({"winner": {"type": "string", "enum": ids}, "output": ANY})
            results = {
                bid: object_schema(
                    {
                        "status": {"type": "string", "enum": ["succeeded", "failed", "cancelled"]},
                        "output": schema,
                        "error": ERROR_SCHEMA,
                    },
                    required=["status"],
                )
                for bid, schema in outputs.items()
            }
            return object_schema({"branches": object_schema(results)})
        return None  # start, end, condition, emit

    def _child_scope(self, container_id: str, which: str) -> ScopeInfo | None:
        for scope in self.graph.scopes:
            c = scope.container
            if c is not None and c.id == container_id:  # type: ignore[attr-defined]
                if which == "body" or scope.name.endswith(f".branches.{which}"):
                    return scope
        return None
