"""Load the agent templates and render a full package from an approved PRD plus the
model-written slots. The model never writes code: everything but the slots comes from the
template skeleton and the PRD."""

import copy
from collections.abc import Sequence
from functools import lru_cache
from pathlib import Path
from typing import Any

import jinja2
import yaml

import zerolag.knowledge.tool  # registers knowledge_search
import zerolag.tools  # noqa: F401  (importing registers every tool)
from zerolag.builder.prd import PrdView
from zerolag.employees.plan import never_employee
from zerolag.models_catalog.catalog import Catalog
from zerolag.skills.library import SkillDoc
from zerolag.tools.registry import REGISTRY

# services/zerolag/zerolag/generate/templates.py -> repo root (the image mirrors the layout).
TEMPLATES_DIR = Path(__file__).resolve().parents[4] / "templates"

SLOT_PATHS = ("prompt.md", "tests/cases.yaml")
# templates/_shared/<dir> -> where it goes in every package: the vendored tools (a
# standalone agent runs them itself) and the SearXNG settings its docker-compose.yml mounts.
SHARED_DIRS = {"tools": "app/zltools", "searxng": "searxng"}


@lru_cache
def manifest(name: str) -> dict[str, Any]:
    return yaml.safe_load((TEMPLATES_DIR / never_employee(name) / "template.yaml").read_text())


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


def uses_knowledge(tools: Any) -> bool:
    """Whether a plan's tools include knowledge_search."""
    return isinstance(tools, list | tuple) and "knowledge_search" in tools


def template_version(name: str) -> str:
    """The template's version as stamped into agent.yaml, e.g. "1.0"."""
    return str(manifest(name)["version"])


def stamp_version(stamp: str) -> str:
    """The version in an agent.yaml `template` stamp. Old stamps (`chat@1`) mean 1.0."""
    version = stamp.partition("@")[2] or "1"
    return f"{version}.0" if version.isdigit() else version


@lru_cache
def _catalog() -> Catalog:
    return Catalog.load(TEMPLATES_DIR.parent / "config" / "models.yaml")


def model_prices(model_id: str, catalog: Catalog | None = None) -> dict[str, float] | None:
    """USD per million tokens for a catalog model, as agent.yaml records them. `catalog` is
    the app's configured one; the repo's config/models.yaml is the fallback."""
    model = (catalog or _catalog()).get(model_id)
    if model is None:
        return None
    return {
        "input_per_mtok": float(model.input_per_mtok),
        "output_per_mtok": float(model.output_per_mtok),
    }


def context(
    prd: PrdView,
    *,
    build_id: str = "local",
    catalog: Catalog | None = None,
    standalone: bool = False,
    skills: Sequence[SkillDoc] = (),
) -> dict[str, Any]:
    """What the skeleton's templates are rendered with. `standalone`: the package as
    downloaded (see `standalone_files`), not as Zerolag builds and hosts it."""
    return {
        "build": build_id,
        "model_prices": model_prices(prd.model_tier.model_id, catalog),
        "prd": prd.model_dump(by_alias=True),
        "template": manifest(never_employee(prd.template)),
        "output_format": prd.output_format,
        "output_schema": prd.output_schema,
        "tools": tool_specs(list(prd.tools)),
        "memory": prd.memory.model_dump(by_alias=True) if prd.memory else None,
        # The skills the plan pins, as agent.yaml lists them; their text is in skills/.
        "skills": [
            {"name": s.name, "description": s.description, "version": s.version} for s in skills
        ],
        # A downloaded knowledge agent searches its knowledge/ snapshot itself, so its package
        # also gets numpy and fastembed, the embedding model in its image, and a README
        # section. Hosted on Zerolag it searches through the gateway: none of that.
        "knowledge": standalone and uses_knowledge(prd.tools),
    }


def render(
    prd: PrdView,
    slots: dict[str, str],
    *,
    build_id: str = "local",
    catalog: Catalog | None = None,
    standalone: bool = False,
    skills: Sequence[SkillDoc] = (),
) -> dict[str, str]:
    """Every file of the agent package, keyed by path. Slots are inserted verbatim. `skills`
    are the plan's pinned skills, packed as `skills/<name>/SKILL.md` and their reference
    files (the agent can't read Zerolag's library when it runs on its own)."""
    skeleton = TEMPLATES_DIR / never_employee(prd.template) / "skeleton"
    env = jinja2.Environment(
        loader=jinja2.FileSystemLoader(skeleton),
        undefined=jinja2.StrictUndefined,
        keep_trailing_newline=True,
        autoescape=False,
    )
    context_ = context(
        prd, build_id=build_id, catalog=catalog, standalone=standalone, skills=skills
    )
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
    for doc in skills:
        files[f"skills/{doc.name}/SKILL.md"] = doc.body
        for rel, text in doc.files.items():
            files[f"skills/{doc.name}/{rel}"] = text
    return files


# The files a standalone render can change (knowledge agents only).
STANDALONE_PATHS = ("Dockerfile", "pyproject.toml", "README.md")


def standalone_files(
    prd: PrdView,
    files: dict[str, str],
    *,
    build_id: str = "local",
    catalog: Catalog | None = None,
    skills: Sequence[SkillDoc] = (),
) -> dict[str, str]:
    """A built package as downloaded: for a knowledge agent, its Dockerfile, pyproject.toml
    and README.md rendered for standalone use (the search dependencies, the model baked into
    the image, how knowledge works offline). Every other file, and every other agent's
    package, is returned as built."""
    if not uses_knowledge(prd.tools):
        return files
    rendered = render(prd, {}, build_id=build_id, catalog=catalog, standalone=True, skills=skills)
    return {**files, **{p: rendered[p] for p in STANDALONE_PATHS if p in files}}
