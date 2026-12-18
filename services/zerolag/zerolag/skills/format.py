"""The SKILL.md format: parsing a text, a folder's files or a zip, with every limit applied."""

import io
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any

import yaml

NAME_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
MAX_NAME = 64
MAX_DESCRIPTION = 300
MAX_BODY = 20_000
MAX_FILES = 20
MAX_FILE_CHARS = 100_000
MAX_TOTAL_BYTES = 1_000_000
TEXT_SUFFIXES = (".md", ".txt", ".csv", ".json", ".yaml", ".yml")
_JUNK_NAMES = {".DS_Store"}


class SkillError(Exception):
    """A plain sentence a person can read."""


@dataclass(frozen=True)
class ParsedSkill:
    name: str
    description: str
    body: str
    files: dict[str, str] = field(default_factory=dict)
    license: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)


_NEEDS = "SKILL.md needs a name and a description at the top, between two lines of ---."


def _split_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    text = text.lstrip("﻿").replace("\r\n", "\n").replace("\r", "\n")
    m = re.match(r"---[ \t]*\n(.*?)\n---[ \t]*(?:\n|$)", text, re.DOTALL)
    if not m:
        raise SkillError(_NEEDS)
    try:
        meta = yaml.safe_load(m.group(1))
    except yaml.YAMLError:
        raise SkillError(_NEEDS) from None
    if not isinstance(meta, dict):
        raise SkillError(_NEEDS)
    return meta, text[m.end() :].strip("\n")


def parse_skill_md(text: str) -> ParsedSkill:
    meta, body = _split_frontmatter(text)
    name = meta.get("name")
    description = meta.get("description")
    if not isinstance(name, str) or not name.strip():
        raise SkillError(_NEEDS)
    if not isinstance(description, str) or not description.strip():
        raise SkillError(_NEEDS)
    name = name.strip()
    description = " ".join(description.split())
    if len(name) > MAX_NAME or not NAME_RE.match(name):
        raise SkillError(
            "A skill's name uses lowercase letters, numbers and single hyphens, "
            f"up to {MAX_NAME} characters."
        )
    if len(description) > MAX_DESCRIPTION:
        raise SkillError(f"A skill's description can be at most {MAX_DESCRIPTION} characters.")
    if len(body) > MAX_BODY:
        raise SkillError(f"SKILL.md can be at most {MAX_BODY:,} characters.")
    lic = meta.get("license")
    extra = {k: v for k, v in meta.items() if k not in ("name", "description", "license")}
    return ParsedSkill(
        name=name,
        description=description,
        body=body,
        license=lic.strip() if isinstance(lic, str) and lic.strip() else None,
        extra=extra,
    )


def _clean_path(path: str) -> str | None:
    """A folder-relative posix path, or None for junk to ignore. Unsafe paths raise."""
    p = PurePosixPath(path.replace("\\", "/"))
    parts = p.parts
    if not parts or "__MACOSX" in parts or parts[-1] in _JUNK_NAMES or parts[-1].startswith("._"):
        return None
    if p.is_absolute() or ".." in parts:
        raise SkillError(f"This skill has a file path that isn't allowed: {path}.")
    return "/".join(parts)


def _decode(path: str, data: bytes) -> str:
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise SkillError(
            f"Skills can hold only text files; {path} isn't readable as text."
        ) from None


def parse_folder(files: dict[str, bytes]) -> ParsedSkill:
    cleaned: dict[str, bytes] = {}
    for path, data in files.items():
        c = _clean_path(path)
        if c is not None:
            cleaned[c] = data
    if "SKILL.md" not in cleaned:
        raise SkillError("This folder has no SKILL.md.")
    parsed = parse_skill_md(_decode("SKILL.md", cleaned.pop("SKILL.md")))
    license_text: str | None = None
    refs: dict[str, str] = {}
    for path in sorted(cleaned):
        data = cleaned[path]
        if PurePosixPath(path).name.upper().startswith("LICENSE"):
            license_text = _decode(path, data).strip()[:200] or None
            continue
        if not path.lower().endswith(TEXT_SUFFIXES):
            raise SkillError(
                f"Skills can hold only instructions and text files for now; this one includes {path}."
            )
        text = _decode(path, data)
        if len(text) > MAX_FILE_CHARS:
            raise SkillError(f"{path} is longer than {MAX_FILE_CHARS:,} characters.")
        refs[path] = text
    if len(refs) > MAX_FILES:
        raise SkillError(f"A skill can have at most {MAX_FILES} reference files.")
    total = len(parsed.body.encode()) + sum(len(t.encode()) for t in refs.values())
    if total > MAX_TOTAL_BYTES:
        raise SkillError("A skill can be at most 1 MB in total.")
    return ParsedSkill(
        name=parsed.name,
        description=parsed.description,
        body=parsed.body,
        files=refs,
        license=parsed.license or license_text,
        extra=parsed.extra,
    )


def parse_zip(data: bytes) -> ParsedSkill:
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise SkillError("That file isn't a zip Zerolag can read.") from None
    with zf:
        entries = [i for i in zf.infolist() if not i.is_dir()]
        if sum(i.file_size for i in entries) > 5 * MAX_TOTAL_BYTES:
            raise SkillError("A skill can be at most 1 MB in total.")
        named = [(i, _clean_path(i.filename)) for i in entries]
        named = [(i, c) for i, c in named if c is not None]
        roots = [c for _, c in named if PurePosixPath(c).name == "SKILL.md"]
        roots = [c for c in roots if len(PurePosixPath(c).parts) <= 2]
        if not roots:
            raise SkillError("This zip has no SKILL.md.")
        if len(roots) > 1:
            raise SkillError("This zip has more than one SKILL.md; upload one skill at a time.")
        prefix = str(PurePosixPath(roots[0]).parent)
        prefix = "" if prefix == "." else prefix + "/"
        files = {
            c[len(prefix) :]: zf.read(i) for i, c in named if c.startswith(prefix) and c != prefix
        }
    return parse_folder(files)
