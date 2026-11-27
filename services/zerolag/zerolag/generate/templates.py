"""Load the agent templates and render a full package from an approved PRD plus the
model-written slots. The model never writes code: everything but the slots comes from the
template skeleton and the PRD."""

from functools import lru_cache
from pathlib import Path
from typing import Any

import jinja2
import yaml

from zerolag.builder.prd import PrdView

# services/zerolag/zerolag/generate/templates.py -> repo root (the image mirrors the layout).
TEMPLATES_DIR = Path(__file__).resolve().parents[4] / "templates"

SLOT_PATHS = ("prompt.md", "tests/cases.yaml")


@lru_cache
def manifest(name: str) -> dict[str, Any]:
    return yaml.safe_load((TEMPLATES_DIR / name / "template.yaml").read_text())


def render(prd: PrdView, slots: dict[str, str]) -> dict[str, str]:
    """Every file of the agent package, keyed by path. Slots are inserted verbatim."""
    skeleton = TEMPLATES_DIR / prd.template / "skeleton"
    env = jinja2.Environment(
        loader=jinja2.FileSystemLoader(skeleton),
        undefined=jinja2.StrictUndefined,
        keep_trailing_newline=True,
        autoescape=False,
    )
    context = {
        "prd": prd.model_dump(by_alias=True),
        "template": manifest(prd.template),
        "output_format": prd.output_format,
        "output_schema": prd.output_schema,
    }
    files: dict[str, str] = {}
    for src in sorted(skeleton.rglob("*")):
        if src.is_dir() or "__pycache__" in src.parts:
            continue
        rel = src.relative_to(skeleton)
        if src.suffix == ".j2":
            files[rel.with_suffix("").as_posix()] = env.get_template(rel.as_posix()).render(context)
        else:
            files[rel.as_posix()] = src.read_text()
    for path in SLOT_PATHS:
        if path in slots:
            files[path] = slots[path]
    return files
