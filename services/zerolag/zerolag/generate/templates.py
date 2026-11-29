"""Load the agent templates and render a full package from an approved PRD plus the
model-written slots. The model never writes code: everything but the slots comes from the
template skeleton and the PRD."""

import copy
from functools import lru_cache
from pathlib import Path
from typing import Any

import jinja2
import yaml

import zerolag.tools  # noqa: F401  (importing registers every tool)
from zerolag.builder.prd import PrdView
from zerolag.tools.registry import REGISTRY

# services/zerolag/zerolag/generate/templates.py -> repo root (the image mirrors the layout).
TEMPLATES_DIR = Path(__file__).resolve().parents[4] / "templates"

SLOT_PATHS = ("prompt.md", "tests/cases.yaml")
# templates/_shared/<dir> -> where it goes in every package: the vendored tools (a
# standalone agent runs them itself) and the SearXNG settings its docker-compose.yml mounts.
SHARED_DIRS = {"tools": "app/zltools", "searxng": "searxng"}


@lru_cache
def manifest(name: str) -> dict[str, Any]:
    return yaml.safe_load((TEMPLATES_DIR / name / "template.yaml").read_text())


def tool_specs(names: list[str]) -> list[dict[str, Any]]:
    """The tools as the agent offers them to its model, verbatim from the registry."""
    return [
        {
            "name": n,
            "description": REGISTRY[n].description,
            "input_schema": copy.deepcopy(REGISTRY[n].input_schema),
        }
        for n in names
    ]


def context(prd: PrdView) -> dict[str, Any]:
    """What the skeleton's templates are rendered with."""
    return {
        "prd": prd.model_dump(by_alias=True),
        "template": manifest(prd.template),
        "output_format": prd.output_format,
        "output_schema": prd.output_schema,
        "tools": tool_specs(list(prd.tools)),
    }


def render(prd: PrdView, slots: dict[str, str]) -> dict[str, str]:
    """Every file of the agent package, keyed by path. Slots are inserted verbatim."""
    skeleton = TEMPLATES_DIR / prd.template / "skeleton"
    env = jinja2.Environment(
        loader=jinja2.FileSystemLoader(skeleton),
        undefined=jinja2.StrictUndefined,
        keep_trailing_newline=True,
        autoescape=False,
    )
    context_ = context(prd)
    files: dict[str, str] = {}
    for shared, into in SHARED_DIRS.items():
        root = TEMPLATES_DIR / "_shared" / shared
        for src in sorted(root.rglob("*")):
            if src.is_file() and "__pycache__" not in src.parts:
                files[f"{into}/{src.relative_to(root).as_posix()}"] = src.read_text()
    for src in sorted(skeleton.rglob("*")):
        if src.is_dir() or "__pycache__" in src.parts:
            continue
        rel = src.relative_to(skeleton)
        if src.suffix == ".j2":
            files[rel.with_suffix("").as_posix()] = env.get_template(rel.as_posix()).render(
                context_
            )
        else:
            files[rel.as_posix()] = src.read_text()
    for path in SLOT_PATHS:
        if path in slots:
            files[path] = slots[path]
    return files
