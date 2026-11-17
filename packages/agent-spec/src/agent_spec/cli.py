"""Command-line interface.

agent-spec validate my-agent.yaml [more.yaml ...] [--catalog DIR ...] [--strict] [--format json]
agent-spec catalog [DIR ...]
agent-spec schema

Without `--catalog`, `validate` uses `$AGENT_BUILDER_CATALOG` (directories separated
by the path separator), or `connectors/catalog` if it exists in the current directory.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from .catalog import Catalog, CatalogError, load_catalog
from .schema import render_schema
from .validation import Report, validate_file

DEFAULT_CATALOG = Path("connectors/catalog")


def _catalog_dirs(args: argparse.Namespace) -> list[str]:
    if args.catalog:
        return args.catalog
    env = os.environ.get("AGENT_BUILDER_CATALOG")
    if env:
        return [d for d in env.split(os.pathsep) if d]
    return [str(DEFAULT_CATALOG)] if DEFAULT_CATALOG.is_dir() else []


def _load(dirs: list[str]) -> Catalog | None:
    try:
        return load_catalog(*dirs) if dirs else None
    except CatalogError as exc:
        print(f"✗ catalog: {exc}", file=sys.stderr)
        raise SystemExit(2) from None


def _print_text(path: str, report: Report) -> None:
    n_err, n_warn = len(report.errors), len(report.warnings)
    if not report.issues:
        print(f"✓ {path}: valid")
        return
    mark = "✗" if n_err else "!"
    summary = ", ".join(
        part
        for part in (
            f"{n_err} error{'s' if n_err != 1 else ''}" if n_err else "",
            f"{n_warn} warning{'s' if n_warn != 1 else ''}" if n_warn else "",
        )
        if part
    )
    print(f"{mark} {path}: {summary}")
    for issue in sorted(report.issues, key=lambda i: (i.severity != "error", i.stage, i.path)):
        print(f"  {issue}")


def _validate(args: argparse.Namespace) -> int:
    catalog = None if args.no_catalog else _load(_catalog_dirs(args))
    if catalog is None and args.format == "text":
        print("! no connector catalog: only the platform connector is checked", file=sys.stderr)
    failed = False
    results = []
    for path in args.files:
        report = validate_file(path, catalog)
        failed |= not report.ok or (args.strict and bool(report.warnings))
        if args.format == "json":
            results.append(
                {
                    "file": path,
                    "ok": report.ok,
                    "issues": [
                        {
                            "severity": i.severity.value,
                            "stage": i.stage.value,
                            "code": i.code,
                            "path": i.path,
                            "message": i.message,
                        }
                        for i in report.issues
                    ],
                }
            )
        else:
            _print_text(path, report)
    if args.format == "json":
        print(json.dumps(results, indent=2))
    return 1 if failed else 0


def _catalog(args: argparse.Namespace) -> int:
    args.catalog = args.dirs
    dirs = _catalog_dirs(args)
    catalog = _load(dirs) or Catalog.builtin()
    for entry in catalog:
        writes = sum(a.writes for a in entry.actions.values())
        print(
            f"{entry.connector_id}@{entry.version}  {entry.kind.value:<8} {entry.auth.value:<8} "
            f"{len(entry.actions)} actions ({writes} write)"
        )
    print(f"✓ {len(catalog)} entries", file=sys.stderr)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent-spec", description="Agent spec tools")
    sub = parser.add_subparsers(dest="command", required=True)

    v = sub.add_parser("validate", help="validate one or more spec files")
    v.add_argument("files", nargs="+", help="spec files (.yaml, .yml or .json)")
    v.add_argument("--strict", action="store_true", help="treat warnings as failures")
    v.add_argument("--format", choices=["text", "json"], default="text")
    v.add_argument(
        "--catalog",
        action="append",
        metavar="DIR",
        help="connector catalog directory (repeatable)",
    )
    v.add_argument("--no-catalog", action="store_true", help="skip the connector catalog checks")
    v.set_defaults(func=_validate)

    c = sub.add_parser("catalog", help="check and list connector catalog entries")
    c.add_argument("dirs", nargs="*", help="catalog directories (default: as for validate)")
    c.set_defaults(func=_catalog)

    s = sub.add_parser("schema", help="print the JSON Schema for agent specs")
    s.set_defaults(func=lambda _args: sys.stdout.write(render_schema()) and 0)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
