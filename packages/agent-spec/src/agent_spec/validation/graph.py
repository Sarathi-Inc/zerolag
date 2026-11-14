"""The workflow as a tree of scopes, each a small directed graph.

A *scope* is the top-level workflow, a `parallel` branch or a `foreach` body.
Inside a scope exactly one successor is taken after each node, so a run follows
a single path through it. Concurrency only exists between the branches of a
`parallel` node, which are separate scopes. That is why fan-in inside a scope
is always mutually exclusive (ADR 0002, *Fan-in in the main graph*).
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

from ..nodes import (
    ApprovalNode,
    ConditionNode,
    EndNode,
    ForeachNode,
    ParallelNode,
    Scope,
    StartNode,
    WaitNode,
)
from ..spec import AgentSpec

AnyNode = Any  # any node model; kept loose to avoid repeating the node union


@dataclass(frozen=True, slots=True)
class Edge:
    target: str
    kind: str  # "success" | "failure"
    label: str  # the spec field, e.g. "on_success", "cases[0]"


def edges(node: AnyNode) -> list[Edge]:
    """Outgoing edges of a node, labelled success or failure."""
    out: list[Edge] = []

    def add(target: str | None, kind: str, label: str) -> None:
        if target is not None:
            out.append(Edge(target, kind, label))

    if isinstance(node, EndNode):
        return out
    if isinstance(node, ConditionNode):
        for i, case in enumerate(node.cases):
            add(case.next, "success", f"cases[{i}].next")
        add(node.default, "success", "default")
        add(node.on_failure, "failure", "on_failure")
        return out
    add(getattr(node, "on_success", None), "success", "on_success")
    if isinstance(node, ApprovalNode):
        add(node.on_rejected, "success", "on_rejected")
    if isinstance(node, WaitNode):
        add(node.on_timeout, "failure", "on_timeout")
    if not isinstance(node, StartNode):
        add(getattr(node, "on_failure", None), "failure", "on_failure")
    return out


@dataclass(eq=False)
class ScopeInfo:
    """One scope: its nodes, entry and position in the scope tree."""

    name: str
    nodes: dict[str, AnyNode]
    entry: str
    container: AnyNode | None = None
    parent: ScopeInfo | None = None
    output: str | None = None
    depth: int = 0  # number of enclosing parallel/foreach containers
    children: list[ScopeInfo] = field(default_factory=list)
    _reach: dict[tuple[str, str | None], frozenset[str]] = field(default_factory=dict, repr=False)

    # --- graph helpers -----------------------------------------------------

    def succ(self, node_id: str, kind: str | None = None) -> list[str]:
        node = self.nodes.get(node_id)
        if node is None:
            return []
        return [
            e.target
            for e in edges(node)
            if (kind is None or e.kind == kind) and e.target in self.nodes
        ]

    def reachable_from(self, start: str, removed: str | None = None) -> frozenset[str]:
        """Nodes reachable from `start` (inclusive), optionally with one node removed."""
        key = (start, removed)
        if key not in self._reach:
            seen: set[str] = set()
            if start != removed and start in self.nodes:
                seen.add(start)
                stack = [start]
                while stack:
                    for t in self.succ(stack.pop()):
                        if t != removed and t not in seen:
                            seen.add(t)
                            stack.append(t)
            self._reach[key] = frozenset(seen)
        return self._reach[key]

    def reaches(self, a: str, b: str) -> bool:
        return b in self.reachable_from(a)

    def dominates(self, x: str, n: str) -> bool:
        """Every path from the entry to `n` passes through `x` (and x != n)."""
        if x == n or x not in self.nodes:
            return False
        if x == self.entry:
            return n in self.reachable_from(self.entry)
        return n not in self.reachable_from(self.entry, removed=x)

    def terminals(self) -> list[str]:
        """Nodes that end this scope successfully (no success edge)."""
        return [nid for nid in self.nodes if not self.succ(nid, "success")]

    def ancestors(self) -> Iterator[ScopeInfo]:
        scope: ScopeInfo | None = self
        while scope is not None:
            yield scope
            scope = scope.parent


@dataclass
class Graph:
    """All scopes of a spec, and where each node lives."""

    root: ScopeInfo
    scopes: list[ScopeInfo]
    owner: dict[str, ScopeInfo]  # node ID -> scope containing it
    node: dict[str, AnyNode]
    duplicates: list[str]

    def scope_of(self, node_id: str) -> ScopeInfo | None:
        return self.owner.get(node_id)


def build_graph(spec: AgentSpec) -> Graph:
    scopes: list[ScopeInfo] = []
    owner: dict[str, ScopeInfo] = {}
    node_map: dict[str, AnyNode] = {}
    duplicates: list[str] = []

    def register(scope: ScopeInfo, nodes: tuple[AnyNode, ...]) -> None:
        scopes.append(scope)
        for n in nodes:
            nid = n.id  # type: ignore[attr-defined]
            if nid in node_map:
                duplicates.append(nid)
            else:
                node_map[nid] = n
                owner[nid] = scope
            scope.nodes.setdefault(nid, n)
        for n in nodes:
            if isinstance(n, ParallelNode):
                for b in n.branches:
                    child(scope, n, f"{scope.name}.{n.id}.branches.{b.id}", b)
            elif isinstance(n, ForeachNode):
                child(scope, n, f"{scope.name}.{n.id}.body", n.body)

    def child(parent: ScopeInfo, container: AnyNode, name: str, sub: Scope) -> None:
        info = ScopeInfo(
            name=name,
            nodes={},
            entry=sub.entry,
            container=container,
            parent=parent,
            output=sub.output,
            depth=parent.depth + 1,
        )
        parent.children.append(info)
        register(info, sub.nodes)

    start = next(n.id for n in spec.workflow.nodes if isinstance(n, StartNode))
    root = ScopeInfo(name="workflow", nodes={}, entry=start)
    register(root, spec.workflow.nodes)
    return Graph(root, scopes, owner, node_map, duplicates)


def node_path(graph: Graph, node_id: str) -> str:
    scope = graph.scope_of(node_id)
    return f"{scope.name if scope else 'workflow'}.{node_id}"
