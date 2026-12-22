"""Saving skills for the owner, from the Studio or from a personal token: one set of rules.

Creating, editing, uploading and importing live here so a token obeys exactly what the
Studio's own routes do (collisions, starter skills, limits). `token_id` marks a save as a
token's (its version is authored "token" and never moves what Delegate uses)."""

from typing import Any

import yaml
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.skills import library
from zerolag.skills.fetch import fetch_github_folder
from zerolag.skills.format import (
    MAX_TOTAL_BYTES,
    ParsedSkill,
    SkillError,
    parse_folder,
    parse_zip,
)
from zerolag.skills.library import SkillDoc
from zerolag.skills.models import Skill
from zerolag.tools import public_fetch

NO_SKILL = "There's no such skill in your library."
STARTER_LOCKED = "Zerolag's skills can't be changed; copy it to make your own."
NO_FILE = "Choose a SKILL.md or a zip to upload."
UPLOAD_LIMIT = 5 * MAX_TOTAL_BYTES
TOO_LARGE_UPLOAD = "This upload is too large."
EXISTS = "You already have a skill with that name."
USE_ONLY = "This skill is shared with you to use. Only its owner or an editor can change it."
OWNER_ONLY = "Only the skill's owner can do that."


class SkillIn(BaseModel):
    name: str = Field(max_length=200)
    description: str = Field(max_length=2000)
    body: str = Field(max_length=200_000)
    files: dict[str, str] = Field(default_factory=dict)
    license: str | None = Field(default=None, max_length=200)


class SkillEdit(BaseModel):
    description: str = Field(max_length=2000)
    body: str = Field(max_length=200_000)
    files: dict[str, str] = Field(default_factory=dict)
    license: str | None = Field(default=None, max_length=200)


def build_parsed(
    name: str, description: str, body: str, files: dict[str, str], lic: str | None
) -> ParsedSkill:
    """Run typed fields through the same parser a SKILL.md goes through, so every limit
    and every sentence is the same."""
    meta: dict[str, Any] = {"name": name.strip(), "description": description}
    if lic:
        meta["license"] = lic
    head = yaml.safe_dump(meta, allow_unicode=True, default_flow_style=False, width=10**6)
    folder: dict[str, bytes] = {"SKILL.md": f"---\n{head}---\n{body}".encode()}
    folder.update({path: text.encode() for path, text in files.items()})
    return parse_folder(folder)


def taken(name: str) -> SkillError:
    return SkillError(
        f"You already have a skill called {name}. Rename it or delete the other one first."
    )


async def check_collision(
    db: AsyncSession, owner_id: str, parsed: ParsedSkill, *, source: str, url: str | None = None
) -> None:
    """A name you own is updated only by the same kind of save: an upload over a skill you
    wrote, or an import from the same link. Anything else would overwrite another skill."""
    existing = await library.get(db, owner_id, parsed.name)
    if existing is None or existing.owner_id is None:
        return  # new, or a reserved starter name (library.save refuses it)
    if source == "yours" and existing.source == "yours":
        return
    if source == "imported" and existing.source == "imported" and existing.source_url == url:
        return
    raise taken(parsed.name)


async def fetch_parsed(state: Any, url: str) -> ParsedSkill:
    files = await fetch_github_folder(
        url,
        resolver=getattr(state, "tools_resolver", None) or public_fetch.system_resolver,
        client_factory=getattr(state, "skills_http", None),
    )
    return parse_folder(files)


def parse_upload(data: bytes, filename: str | None) -> ParsedSkill:
    if len(data) > UPLOAD_LIMIT:
        raise SkillError(TOO_LARGE_UPLOAD)
    if not data:
        raise SkillError(NO_FILE)
    if (filename or "").lower().endswith(".zip") or data[:2] == b"PK":
        return parse_zip(data)
    return parse_folder({"SKILL.md": data})


async def editable(
    db: AsyncSession, person_id: str, name: str, skill_owner: str | None = None
) -> Skill:
    """The skill of that name the person may change: their own, or a colleague's shared with
    them at edit level now. A missing one is NO_SKILL; a starter, or a skill shared only for
    use, is locked."""
    entry = await library.find(db, person_id, name, skill_owner)
    if entry is None:
        raise SkillMissing(NO_SKILL)
    if entry.level == "zerolag":
        raise SkillLocked(STARTER_LOCKED)
    if entry.level == "use":
        raise SkillLocked(USE_ONLY)
    return entry.skill


class SkillMissing(SkillError):
    pass


class SkillLocked(SkillError):
    pass


async def create(
    db: AsyncSession, owner_id: str, body: SkillIn, *, token_id: str | None = None
) -> SkillDoc:
    parsed = build_parsed(body.name, body.description, body.body, body.files, body.license)
    existing = await library.get(db, owner_id, parsed.name)
    if existing is not None and existing.owner_id is not None:
        raise SkillError(EXISTS)
    return await library.save(db, owner_id, parsed, source="yours", token_id=token_id)


async def edit(
    db: AsyncSession,
    owner_id: str,
    name: str,
    body: SkillEdit,
    *,
    token_id: str | None = None,
    skill_owner: str | None = None,
) -> SkillDoc:
    """A new version of a skill `owner_id` (the person saving) may change: their own, or a
    colleague's shared with them at edit level (saved in that colleague's library, marked
    as the person's)."""
    skill = await editable(db, owner_id, name, skill_owner)
    parsed = build_parsed(skill.name, body.description, body.body, body.files, body.license)
    assert skill.owner_id is not None  # `editable` refuses Zerolag's
    return await library.save(
        db, skill.owner_id, parsed, source=skill.source, token_id=token_id, editor_id=owner_id
    )


async def upload(
    db: AsyncSession, owner_id: str, data: bytes, filename: str | None, *, token_id: str | None
) -> SkillDoc:
    parsed = parse_upload(data, filename)
    await check_collision(db, owner_id, parsed, source="yours")
    return await library.save(db, owner_id, parsed, source="yours", token_id=token_id)


async def import_link(
    db: AsyncSession, owner_id: str, state: Any, url: str, *, token_id: str | None = None
) -> tuple[SkillDoc, ParsedSkill]:
    link = url.strip()
    parsed = await fetch_parsed(state, link)
    await check_collision(db, owner_id, parsed, source="imported", url=link)
    doc = await library.save(
        db, owner_id, parsed, source="imported", source_url=link, token_id=token_id
    )
    return doc, parsed
