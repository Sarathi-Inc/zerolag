"""Fail if a production dependency of the builder UI has a licence outside the policy
(ADR 0006, ADR 0014; #167).

    uv run python scripts/check_ui_licenses.py [--app apps/builder-ui]

The licences come from `pnpm licenses list --prod --json`, which reads each installed
package's own metadata. Allowed: the policy's `allowed` licences (licenses.toml), and the
packages named in `[npm-exceptions]`, each citing its ADR. Build-only tools (TypeScript,
the test runner) aren't production dependencies, so they aren't checked here.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tomllib
from pathlib import Path

from check_licenses import expression_allowed

ROOT = Path(__file__).resolve().parents[1]


def violations(listing: dict[str, list[dict]], policy: dict) -> list[str]:
    """Each package whose licence isn't allowed and isn't a recorded exception."""
    allowed = set(policy.get("allowed", []))
    exceptions = policy.get("npm-exceptions", {})
    problems = []
    for license, packages in sorted(listing.items()):
        for package in packages:
            name = package["name"]
            if expression_allowed(license, allowed):
                continue
            exception = exceptions.get(name)
            if exception and exception.get("license") == license:
                continue
            versions = ", ".join(package.get("versions") or [])
            problems.append(f"{name}@{versions}: {license}")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--app", default=str(ROOT / "apps" / "builder-ui"))
    parser.add_argument("--policy", default=str(ROOT / "licenses.toml"))
    args = parser.parse_args(argv)
    policy = tomllib.loads(Path(args.policy).read_text())
    out = subprocess.run(
        ["pnpm", "licenses", "list", "--prod", "--json"],  # noqa: S607
        cwd=args.app,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    listing = json.loads(out)
    problems = violations(listing, policy)
    count = sum(len(v) for v in listing.values())
    for problem in problems:
        print(f"not allowed: {problem}")
    print(f"{count} packages checked, {len(problems)} violation(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
