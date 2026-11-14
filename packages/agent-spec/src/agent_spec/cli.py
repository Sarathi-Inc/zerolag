"""Command-line interface.

agent-spec validate my-agent.yaml [more.yaml ...] [--strict] [--format json]
agent-spec schema
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence

from .schema import render_schema
from .validation import Report, validate_file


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
    failed = False
    results = []
    for path in args.files:
        report = validate_file(path)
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


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent-spec", description="Agent spec tools")
    sub = parser.add_subparsers(dest="command", required=True)

    v = sub.add_parser("validate", help="validate one or more spec files")
    v.add_argument("files", nargs="+", help="spec files (.yaml, .yml or .json)")
    v.add_argument("--strict", action="store_true", help="treat warnings as failures")
    v.add_argument("--format", choices=["text", "json"], default="text")
    v.set_defaults(func=_validate)

    s = sub.add_parser("schema", help="print the JSON Schema for agent specs")
    s.set_defaults(func=lambda _args: sys.stdout.write(render_schema()) and 0)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
