"""Builder evals skip work that can't change: a case that passed is skipped while nothing the
model sees has changed since, and `--rerun-failed` re-runs only the latest run's failures.

A pass is keyed by the case, the model, whether it builds, and a fingerprint of the source that
shapes the conversation (builder, tools, model catalog, employee plans, generator, gateway,
config, eval driver and scoring, models config; templates too when building). Any edit to
those files misses the cache."""

import hashlib
import json
import re
from pathlib import Path

from zerolag.evals.cases import EvalCase

SERVICE_ROOT = Path(__file__).resolve().parents[2]
REPO_ROOT = SERVICE_ROOT.parents[1]

_INPUTS = (
    ("service", "zerolag/builder", "**/*.py"),
    ("service", "zerolag/tools", "**/*.py"),
    ("service", "zerolag/models_catalog", "**/*.py"),
    # limits and checks the builder prompt renders or the plan is validated with
    ("service", "zerolag/employees", "**/*.py"),
    ("service", "zerolag/generate", "**/*.py"),
    ("service", "zerolag/proxy", "**/*.py"),
    ("service", "zerolag", "config.py"),
    ("service", "zerolag/evals", "driver.py"),
    ("service", "zerolag/evals", "cases.py"),
    ("service", "zerolag/evals", "scoring.py"),
    ("repo", "config", "models.yaml"),
)
_BUILD_INPUTS = (("repo", "templates", "**/*"),)


def slug(model: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", model.lower()).strip("-")


def source_fingerprint(build: bool) -> str:
    h = hashlib.sha256()
    for root_name, rel, pattern in _INPUTS + (_BUILD_INPUTS if build else ()):
        root = SERVICE_ROOT if root_name == "service" else REPO_ROOT
        base = root / rel
        for path in sorted(p for p in base.glob(pattern) if p.is_file()):
            if "__pycache__" in path.parts:
                continue
            h.update(f"{root_name}:{path.relative_to(root)}\0".encode())
            h.update(path.read_bytes())
            h.update(b"\0")
    return h.hexdigest()


def case_key(case: EvalCase, model: str, build: bool, fingerprint: str) -> str:
    raw = "\0".join((case.model_dump_json(), model, str(build), fingerprint))
    return hashlib.sha256(raw.encode()).hexdigest()


def load_passes(path: Path) -> set[str]:
    if not path.exists():
        return set()
    return set(json.loads(path.read_text()))


def save_passes(path: Path, keys: set[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(sorted(keys)))


def failed_ids(results_dir: Path, model: str) -> list[str]:
    """Case ids that failed in the newest results file for this model."""
    files = sorted(results_dir.glob(f"*-{slug(model)}.json"))
    if not files:
        raise ValueError(f"No earlier results for {model} to re-run.")
    data = json.loads(files[-1].read_text())
    return [c["case"]["id"] for c in data["cases"] if c["failures"]]
