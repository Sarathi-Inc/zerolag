"""The four validation stages (technical guide §6).

    from agent_spec import load_spec
    from agent_spec.validation import validate

    report = validate(load_spec("agent.yaml"))
    if not report.ok:
        for issue in report.errors:
            print(issue)

An invalid spec cannot be packaged or published: publishing requires `report.ok`.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from ..loader import SpecLoadError, load_spec, parse_spec
from ..spec import AgentSpec
from . import operational, security, semantic, structural
from .graph import build_graph
from .issues import Issue, Report, Severity, Stage
from .references import References

__all__ = ["Issue", "Report", "Severity", "Stage", "validate", "validate_data", "validate_file"]


def validate(spec: AgentSpec) -> Report:
    """Run the structural, semantic, security and operational stages."""
    graph = build_graph(spec)
    issues = structural.check(spec, graph)
    issues += semantic.check(spec, graph, References(spec, graph))
    issues += security.check(spec, graph)
    issues += operational.check(spec, graph)
    return Report(issues)


def shape_issues(exc: ValidationError) -> list[Issue]:
    """Turn model validation errors into issues with readable paths."""
    issues: list[Issue] = []
    for err in exc.errors():
        parts: list[str] = []
        locs = err["loc"]
        for i, loc in enumerate(locs):
            if isinstance(loc, int):
                parts.append(f"[{loc}]")
            elif loc in _UNION_TAGS and i + 1 < len(locs):
                continue  # a discriminator tag pydantic inserts before the variant's fields
            else:
                parts.append(f".{loc}" if parts else str(loc))
        message = err["msg"].removeprefix("Value error, ")
        issues.append(Issue(Stage.SHAPE, err["type"], "".join(parts) or "spec", message))
    return issues


_UNION_TAGS = frozenset(
    {
        "start",
        "end",
        "transform",
        "model",
        "connector",
        "condition",
        "parallel",
        "foreach",
        "approval",
        "wait",
        "emit",
        "ref",
        "const",
    }
)


def validate_data(data: Mapping[str, Any]) -> Report:
    """Validate a parsed document: shape first, then the four stages."""
    try:
        spec = parse_spec(data)
    except ValidationError as exc:
        return Report(shape_issues(exc))
    return validate(spec)


def validate_file(path: str | Path) -> Report:
    try:
        spec = load_spec(path)
    except SpecLoadError as exc:
        return Report([Issue(Stage.SHAPE, "unreadable", str(path), str(exc))])
    except ValidationError as exc:
        return Report(shape_issues(exc))
    return validate(spec)
