"""The builder's skills: the platform's reviewed set, and the rules that load them
(technical guide §7; ADR 0013 §1, §2; #163).

* Only skills listed in `reviewed.yaml`, approved, whose SKILL.md has exactly the listed
  hash, ever load. Anything else here is ignored; a listed skill whose file changed is
  refused outright (`SkillRefused`), so an edit can't slip in unreviewed.
* Which role gets which skill is a fixed rule (`FOR_ROLE`). A model never picks them.
* A draft records the skills that shaped it in `skills_used` (id, version, hash).
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent

FOR_ROLE: dict[str, tuple[str, ...]] = {
    "planner": ("approval-workflow",),
    "spec_writer": ("spec-format", "approval-workflow"),
    "prompt_writer": ("model-steps",),
    "test_writer": ("spec-tests",),
}


class SkillRefused(Exception):
    pass


@dataclass(frozen=True)
class Skill:
    id: str
    version: str
    content_hash: str
    text: str  # the SKILL.md body, after its front matter
    files: dict[str, str]  # its other files (an example spec), by name

    def use(self) -> dict[str, str]:
        """How a spec records it (`skills_used`)."""
        return {"id": self.id, "version": self.version, "content_hash": self.content_hash}


def digest(skill_dir: Path) -> str:
    """A skill's hash covers every file in its directory, names and contents, so no part
    of it (an example included) can change without a new review."""
    h = hashlib.sha256()
    for path in sorted(p for p in skill_dir.rglob("*") if _part_of(p, skill_dir)):
        h.update(path.relative_to(skill_dir).as_posix().encode() + b"\0")
        h.update(path.read_bytes() + b"\0")
    return "sha256:" + h.hexdigest()


def _part_of(path: Path, skill_dir: Path) -> bool:
    """A skill's own files: not hidden ones a desktop or an editor leaves (.DS_Store)."""
    parts = path.relative_to(skill_dir).parts
    return path.is_file() and not any(p.startswith(".") or p == "__pycache__" for p in parts)


def load(root: Path = HERE) -> dict[str, Skill]:
    """The reviewed set, verified. Raises SkillRefused if a listed skill doesn't match."""
    import yaml

    listed = yaml.safe_load((root / "reviewed.yaml").read_text(encoding="utf-8")) or {}
    skills: dict[str, Skill] = {}
    for entry in listed.get("skills") or ():
        if entry.get("review") != "approved":
            continue
        path = root / entry["id"] / "SKILL.md"
        if not path.is_file():
            raise SkillRefused(f"skill {entry['id']} is listed but missing")
        actual = digest(path.parent)
        if actual != entry["sha256"]:
            raise SkillRefused(
                f"skill {entry['id']} doesn't match its reviewed hash: it changed after review"
            )
        text = path.read_text(encoding="utf-8")
        body = text.split("\n---\n", 1)[1] if text.startswith("---\n") else text
        files = {
            p.name: p.read_text(encoding="utf-8")
            for p in sorted(path.parent.iterdir())
            if _part_of(p, path.parent) and p.name != "SKILL.md"
        }
        skills[entry["id"]] = Skill(entry["id"], str(entry["version"]), actual, body.strip(), files)
    return skills


@cache
def reviewed() -> dict[str, Skill]:
    return load()


def for_role(role: str, skills: dict[str, Skill] | None = None) -> list[Skill]:
    """The skills a role gets: by rule, and only from the reviewed set."""
    available = reviewed() if skills is None else skills
    chosen = []
    for skill_id in FOR_ROLE.get(role, ()):
        if skill_id not in available:
            raise SkillRefused(f"the {role} needs skill {skill_id}, which isn't reviewed")
        chosen.append(available[skill_id])
    return chosen


def as_input(skills: list[Skill]) -> list[dict[str, Any]]:
    """Skills as a role's input: reviewed guidance, given beside the data."""
    return [{"skill": s.id, "guidance": s.text, **s.files} for s in skills]
