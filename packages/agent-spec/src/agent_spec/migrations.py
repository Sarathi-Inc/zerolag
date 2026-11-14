"""Upgrading specs written for older schema versions.

Runs that are already in flight carry the spec they started with, so the worker
must still read every schema version it ever accepted. `migrate()` upgrades an
older document, one version at a time, to `SCHEMA_VERSION` before validation.
A migration may only drop or rename things that had no effect on how a run
behaves; anything else needs a new major version and an ADR.
"""

from __future__ import annotations

import copy
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any

from .common import SCHEMA_VERSION


@dataclass
class Migration:
    """The result of upgrading a document."""

    data: dict[str, Any]
    from_version: str | None
    notes: list[str] = field(default_factory=list)

    @property
    def upgraded(self) -> bool:
        return self.from_version is not None and self.from_version != SCHEMA_VERSION


def _nodes(nodes: list[dict[str, Any]], path: str) -> Iterator[tuple[dict[str, Any], str]]:
    for i, node in enumerate(nodes):
        if not isinstance(node, dict):
            continue
        here = f"{path}[{i}]"
        yield node, here
        for b, branch in enumerate(node.get("branches") or []):
            if isinstance(branch, dict):
                yield from _nodes(branch.get("nodes") or [], f"{here}.branches[{b}].nodes")
        body = node.get("body")
        if isinstance(body, dict):
            yield from _nodes(body.get("nodes") or [], f"{here}.body.nodes")


def _0_1_to_0_2(data: dict[str, Any], notes: list[str]) -> None:
    """Issue #48: drop node-level `max_attempts`; attempts come from `retry_policy`.

    The engine never read the field, so removing it changes no run's behaviour.
    """
    workflow = data.get("workflow")
    nodes = workflow.get("nodes") if isinstance(workflow, dict) else None
    if not isinstance(nodes, list):
        return
    for node, path in _nodes(nodes, "workflow.nodes"):
        if "max_attempts" in node:
            value = node.pop("max_attempts")
            if value != 1:
                notes.append(
                    f"{path}.max_attempts={value} was removed: it never had an effect. "
                    "Set attempts with retry_policies instead"
                )


STEPS: dict[str, tuple[str, Callable[[dict[str, Any], list[str]], None]]] = {
    "0.1.0": ("0.2.0", _0_1_to_0_2),
}


def migrate(document: Mapping[str, Any]) -> Migration:
    """Upgrade a spec document to the current schema version. Unknown versions are left alone."""
    data = copy.deepcopy(dict(document))
    original = data.get("schema_version")
    version = original
    notes: list[str] = []
    while isinstance(version, str) and version in STEPS:
        target, step = STEPS[version]
        step(data, notes)
        data["schema_version"] = target
        version = target
    return Migration(data, original if isinstance(original, str) else None, notes)
