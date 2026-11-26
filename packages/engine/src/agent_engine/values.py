"""Resolving references and mappings against a run's data."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from agent_spec.nodes import Const, ListValue, Mapping
from agent_spec.refs import Index, Name, Root, parse_reference


class Absent(Exception):
    """The referenced value does not exist in this run (an optional reference)."""


@dataclass
class Frame:
    """Values visible to the nodes of one scope instance.

    A frame belongs to the top-level workflow, to one `parallel` branch, or to one
    `foreach` item. Lookups fall back to the enclosing frame, which mirrors the
    visibility rules of ADR 0004 (the validator has already checked them).
    """

    prefix: str
    parent: Frame | None = None
    outputs: dict[str, Any] = field(default_factory=dict)
    errors: dict[str, dict[str, Any]] = field(default_factory=dict)
    each: dict[str, dict[str, Any]] = field(default_factory=dict)
    foreach_prefixes: dict[str, str] = field(default_factory=dict)

    def child(self, prefix: str) -> Frame:
        return Frame(prefix=prefix, parent=self)

    def chain(self) -> list[Frame]:
        frames: list[Frame] = []
        f: Frame | None = self
        while f is not None:
            frames.append(f)
            f = f.parent
        return frames

    def visible_nodes(self) -> dict[str, dict[str, Any]]:
        """`nodes.*` as CEL sees it: outer frames first, inner frames override."""
        view: dict[str, dict[str, Any]] = {}
        for f in reversed(self.chain()):
            for nid, out in f.outputs.items():
                view[nid] = {"output": out}
            for nid, err in f.errors.items():
                view[nid] = {"error": err}
        return view

    def visible_each(self) -> dict[str, dict[str, Any]]:
        view: dict[str, dict[str, Any]] = {}
        for f in reversed(self.chain()):
            view.update(f.each)
        return view


@dataclass(frozen=True)
class RunContext:
    input: dict[str, Any]
    run: dict[str, str]
    conversation: dict[str, Any] | None = None  # a chat agent's (ADR 0020 §2)


def _walk(value: Any, segments: tuple[Any, ...]) -> Any:
    for seg in segments:
        if isinstance(seg, Index):
            if not isinstance(value, list) or seg.value >= len(value):
                raise Absent
            value = value[seg.value]
        else:
            key = seg.name if isinstance(seg, Name) else seg.value
            if not isinstance(value, dict) or key not in value:
                raise Absent
            value = value[key]
    return value


def resolve(text: str, frame: Frame, ctx: RunContext) -> Any:
    """Resolve a reference. Raises Absent if the value isn't there."""
    ref = parse_reference(text)
    segs = ref.segments
    if ref.root is Root.INPUT:
        return _walk(ctx.input, segs)
    if ref.root is Root.RUN:
        return ctx.run[segs[0].name]  # type: ignore[union-attr]
    if ref.root is Root.CONVERSATION:
        if ctx.conversation is None:
            raise Absent
        return _walk(ctx.conversation, segs)
    node_id = ref.node_id or ""
    part = segs[1].name  # type: ignore[union-attr]
    if ref.root is Root.EACH:
        each = frame.visible_each().get(node_id)
        if each is None:
            raise Absent
        return _walk(each[part], segs[2:])
    for f in frame.chain():
        if part == "output" and node_id in f.outputs:
            return _walk(f.outputs[node_id], segs[2:])
        if part == "error" and node_id in f.errors:
            return _walk(f.errors[node_id], segs[2:])
    raise Absent


def resolve_mapping(mapping: Mapping, frame: Frame, ctx: RunContext) -> dict[str, Any]:
    """Build an object from a mapping. Optional references that are absent are left out."""
    out: dict[str, Any] = {}
    for key, value in mapping.items():
        if isinstance(value, ListValue):  # in order; an absent optional item is left out
            out[key] = [v for item in value.list for v in _one(item, frame, ctx)]
            continue
        for v in _one(value, frame, ctx):
            out[key] = v
    return out


def _one(value: Any, frame: Frame, ctx: RunContext) -> list[Any]:
    """A reference's or constant's value, or nothing if it's an absent optional one."""
    if isinstance(value, Const):
        return [value.const]
    try:
        return [resolve(value.ref, frame, ctx)]
    except Absent:
        return []
