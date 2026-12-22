"""Skills packed into an agent's version: what `use_skill` and `skill_file` read.

`zerolag/tools/skills_local.py` reads them from a package folder; a native agent has them
as a mapping instead (`AgentConfig.skills`, `skills/<name>/SKILL.md` and reference files,
keyed by path) with the index from agent.yaml (`AgentConfig.skill_index`). The texts, the
tool specs and the `<skill ...>` result format are skills_local's own. A file is read only
when it is one the skill lists, so no path from the model can reach anything else.
"""

from collections.abc import Iterable, Mapping
from typing import Any

from zerolag.tools.skills_local import (
    MAX_SKILL_CALLS,
    NAMES,
    NO_FILE,
    NOT_AVAILABLE,
    NOT_YOURS,
    SKILL_FILE,
    SKILL_FILE_NAME,
    TOO_MANY,
    USE_SKILL,
    _block,
    section,
    specs,
)

__all__ = [
    "MAX_SKILL_CALLS",
    "NAMES",
    "SKILL_FILE",
    "TOO_MANY",
    "USE_SKILL",
    "file",
    "index",
    "section",
    "specs",
    "use",
]


def index(found: Iterable[Any]) -> list[dict[str, Any]]:
    """The agent's skills, `[{name, description, version}]`, from agent.yaml's `skills`."""
    return [
        {
            "name": s["name"],
            "description": str(s.get("description", "")),
            "version": s.get("version"),
        }
        for s in found or []
        if isinstance(s, dict) and isinstance(s.get("name"), str)
    ]


def _listed(files: Mapping[str, str], name: str) -> list[str]:
    """The reference files a skill holds, as paths relative to its folder."""
    prefix = f"skills/{name}/"
    return sorted(
        p[len(prefix) :]
        for p in files
        if p.startswith(prefix) and p[len(prefix) :] != SKILL_FILE_NAME
    )


def _find(
    files: Mapping[str, str], skills: list[dict[str, Any]], name: Any
) -> dict[str, Any] | str:
    """The listed skill, or the sentence to answer with."""
    skill = next((s for s in skills if isinstance(name, str) and s["name"] == name), None)
    if skill is None:
        return NOT_YOURS
    if f"skills/{skill['name']}/{SKILL_FILE_NAME}" not in files:
        return NOT_AVAILABLE
    return skill


def use(files: Mapping[str, str], skills: list[dict[str, Any]], name: Any) -> str:
    """The skill's text in a `<skill>` block, with the reference files it lists."""
    skill = _find(files, skills, name)
    if isinstance(skill, str):
        return skill
    body = files[f"skills/{skill['name']}/{SKILL_FILE_NAME}"]
    listed = _listed(files, skill["name"])
    tail = ("\n\nReference files (read with skill_file): " + ", ".join(listed)) if listed else ""
    return _block(skill["name"], skill["version"], body + tail)


def file(files: Mapping[str, str], skills: list[dict[str, Any]], name: Any, path: Any) -> str:
    """One reference file of a skill, only when the skill lists it (so `../x` and absolute
    paths find nothing)."""
    skill = _find(files, skills, name)
    if isinstance(skill, str):
        return skill
    if not isinstance(path, str) or path not in _listed(files, skill["name"]):
        return NO_FILE
    text = files[f"skills/{skill['name']}/{path}"]
    return _block(skill["name"], skill["version"], f"File {path}:\n{text}")
