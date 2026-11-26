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

from ..catalog import Catalog
from ..common import SCHEMA_VERSION
from ..loader import SpecLoadError, parse_spec, read_document
from ..migrations import migrate
from ..spec import AgentSpec
from . import operational, security, semantic, structural
from .graph import build_graph
from .issues import Issue, Report, Severity, Stage
from .references import References

__all__ = ["Issue", "Report", "Severity", "Stage", "validate", "validate_data", "validate_file"]


def validate(spec: AgentSpec, catalog: Catalog | None = None) -> Report:
    """Run the structural, semantic, security and operational stages.

    With a `catalog`, connectors are checked against their reviewed entries (ADR 0009).
    Publishing and running always pass one; without it only the built-in
    `platform` connector is checked, which suits editing a spec offline.
    """
    graph = build_graph(spec)
    issues = structural.check(spec, graph)
    issues += semantic.check(spec, graph, References(spec, graph))
    issues += security.check(spec, graph, catalog)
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
        "list",
    }
)


def validate_data(data: Mapping[str, Any], catalog: Catalog | None = None) -> Report:
    """Validate a parsed document: shape first, then the four stages."""
    try:
        spec = parse_spec(data)
    except ValidationError as exc:
        return Report(shape_issues(exc))
    report = validate(spec, catalog)
    report.issues[:0] = migration_warnings(data)
    return report


def migration_warnings(data: Mapping[str, Any]) -> list[Issue]:
    """Warn when a document uses an older schema version that was upgraded on load."""
    migration = migrate(data)
    if not migration.upgraded:
        return []
    issues = [
        Issue(
            Stage.SHAPE,
            "schema_upgraded",
            "schema_version",
            f"written for schema {migration.from_version}; upgraded to {SCHEMA_VERSION} on load. "
            f"Update the file to schema_version {SCHEMA_VERSION}",
            Severity.WARNING,
        )
    ]
    issues += [
        Issue(Stage.SHAPE, "schema_upgrade_change", "spec", note, Severity.WARNING)
        for note in migration.notes
    ]
    return issues


def validate_file(path: str | Path, catalog: Catalog | None = None) -> Report:
    try:
        data = read_document(path)
    except SpecLoadError as exc:
        return Report([Issue(Stage.SHAPE, "unreadable", str(path), str(exc))])
    return validate_data(data, catalog)
