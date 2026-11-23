"""Which CI jobs a change needs (.github/workflows/ci.yml).

Actions minutes are finite, and a full CI run costs about 36 of them, so the heavy
jobs only run when their code changes:

* pull requests: the Python suite on one version, unless only docs changed; the image,
  sandbox and real-model jobs only for changes that touch them;
* the nightly run: everything, on both Python versions, if `main` changed since the
  last one, and nothing otherwise;
* a manual run (workflow_dispatch): everything.

A change to CI itself runs everything, so CI is tested by the change that alters it.

    python scripts/ci_changes.py   # prints GitHub Actions outputs: name=value lines
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Iterable

DOCS = (".md",)
DOCS_DIRS = ("docs/", ".github/ISSUE_TEMPLATE/")
DOCS_FILES = ("LICENSE", "NOTICE", ".github/PULL_REQUEST_TEMPLATE.md")

CI_ITSELF = (".github/workflows/", "scripts/ci_changes.py")

PIECE_RUNTIME = (
    "runtime/",
    "connectors/",
    "deploy/sandbox/",
    "deploy/egress/",
    "deploy/mcp-base/",
    "packages/sandbox/",
    "packages/packaging/",
    "packages/mcp-host/",
    "packages/worker/src/agent_worker/sandboxes.py",
    "packages/worker/src/agent_worker/connectors.py",
    "packages/worker/src/agent_worker/mcp_connectors.py",
    "packages/worker/tests/test_sandboxed_run.py",
    "packages/worker/tests/test_first_connectors.py",
    "scripts/build_pieces.py",
    "scripts/package_smoke.py",
    "uv.lock",
)
GVISOR = (
    "packages/sandbox/",
    "deploy/sandbox/",
    "deploy/egress/",
    "packages/worker/src/agent_worker/sandboxes.py",
    "packages/worker/tests/test_sandboxed_run.py",
    "scripts/seccomp_profile.py",
    "scripts/sandbox_benchmark.py",
)
MODEL = (
    "packages/model-proxy/",
    "deploy/model-proxy/",
    "packages/worker/src/agent_worker/models.py",
    "packages/worker/tests/test_real_models.py",
)
COMPOSE = ("deploy/",)
UI = ("apps/builder-ui/", "scripts/check_ui_licenses.py", "licenses.toml")

ALL_PYTHONS = ["3.12", "3.13"]
PR_PYTHONS = ["3.13"]


def _docs_only(path: str) -> bool:
    return path.endswith(DOCS) or path.startswith(DOCS_DIRS) or path in DOCS_FILES


def _touches(files: list[str], prefixes: tuple[str, ...]) -> bool:
    return any(f == p or f.startswith(p) for f in files for p in prefixes)


def decide(event: str, files: Iterable[str]) -> dict[str, str]:
    """The outputs for one CI run: which jobs run, and on which Pythons."""
    files = [f for f in files if f]
    everything = {
        "code": "true",
        "piece_runtime": "true",
        "gvisor": "true",
        "model": "true",
        "compose": "true",
        "ui": "true",
        "pythons": json.dumps(ALL_PYTHONS),
    }
    if event == "workflow_dispatch":
        return everything
    if event == "schedule":  # nightly: all of it, if main changed since the last run
        if files:
            return everything
        # The jobs are skipped; the list stays non-empty so the matrix is always valid.
        return {
            **{k: "false" for k in everything if k != "pythons"},
            "pythons": json.dumps(ALL_PYTHONS),
        }
    # A pull request.
    if _touches(files, CI_ITSELF):
        return everything
    python_code = [f for f in files if not _docs_only(f) and not f.startswith("apps/builder-ui/")]
    return {
        "code": str(bool(python_code)).lower(),
        "piece_runtime": str(_touches(files, PIECE_RUNTIME)).lower(),
        "gvisor": str(_touches(files, GVISOR)).lower(),
        "model": str(_touches(files, MODEL)).lower(),
        "compose": str(_touches(files, COMPOSE)).lower(),
        "ui": str(_touches(files, UI)).lower(),
        "pythons": json.dumps(PR_PYTHONS),
    }


def changed_files(event: str) -> list[str]:
    def git(*args: str) -> list[str]:
        out = subprocess.run(  # noqa: S603 - fixed arguments, git from the runner's PATH
            ["git", *args],  # noqa: S607
            check=True,
            capture_output=True,
            text=True,
        ).stdout
        return [line.strip() for line in out.splitlines() if line.strip()]

    if event == "pull_request":
        return git("diff", "--name-only", f"{os.environ['BASE_SHA']}...HEAD")
    if event == "schedule":  # what landed on main since yesterday's run
        return git("log", "--since=25 hours ago", "--name-only", "--pretty=format:")
    return []


def main() -> int:
    event = os.environ.get("GITHUB_EVENT_NAME", "workflow_dispatch")
    files = changed_files(event)
    for name, value in decide(event, files).items():
        print(f"{name}={value}")
    print(f"{len(files)} files changed ({event})", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
