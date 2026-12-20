"""The skill library: save, read, resolve versions, delete, Delegate's use, starter sync."""

from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import delete as sql_delete
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.builder.models import PrdVersion, Project
from zerolag.orgs.models import Share
from zerolag.skills.format import ParsedSkill, SkillError, parse_folder
from zerolag.skills.models import Skill, SkillPref, SkillVersion


@dataclass(frozen=True)
class SkillDoc:
    name: str
    description: str
    version: int
    body: str
    files: dict[str, str]
    source: str


def _doc(skill: Skill, v: SkillVersion) -> SkillDoc:
    return SkillDoc(
        name=skill.name,
        description=v.description,
        version=v.version,
        body=v.body,
        files=dict(v.files or {}),
        source=skill.source,
    )


async def _latest(db: AsyncSession, skill_id: str, authors: tuple[str, ...] | None = None):
    q = select(SkillVersion).where(SkillVersion.skill_id == skill_id)
    if authors:
        q = q.where(SkillVersion.author.in_(authors))
    return (await db.execute(q.order_by(SkillVersion.version.desc()).limit(1))).scalar_one_or_none()


async def get(db: AsyncSession, owner_id: str, name: str) -> Skill | None:
    """The owner's skill of that name, else Zerolag's (the owner's name can't clash)."""
    q = select(Skill).where(
        Skill.name == name, or_(Skill.owner_id == owner_id, Skill.owner_id.is_(None))
    )
    rows = (await db.execute(q)).scalars().all()
    return next((r for r in rows if r.owner_id == owner_id), rows[0] if rows else None)


async def visible(db: AsyncSession, owner_id: str) -> list[Skill]:
    q = (
        select(Skill)
        .where(or_(Skill.owner_id == owner_id, Skill.owner_id.is_(None)))
        .order_by(Skill.name)
    )
    return list((await db.execute(q)).scalars())


async def resolve(
    db: AsyncSession, owner_id: str, name: str, version: int | None
) -> SkillDoc | None:
    skill = await get(db, owner_id, name)
    if skill is None:
        return None
    if version is None:
        v = await _latest(db, skill.id)
    else:
        v = await db.get(SkillVersion, (skill.id, version))
    return _doc(skill, v) if v else None


async def _pref(db: AsyncSession, owner_id: str, skill_id: str) -> SkillPref | None:
    return await db.get(SkillPref, (owner_id, skill_id))


async def _pref_for_write(db: AsyncSession, owner_id: str, skill_id: str) -> SkillPref:
    pref = await _pref(db, owner_id, skill_id)
    if pref is None:
        pref = SkillPref(owner_id=owner_id, skill_id=skill_id, delegate_enabled=True)
        db.add(pref)
    return pref


async def save(
    db: AsyncSession,
    owner_id: str,
    parsed: ParsedSkill,
    *,
    source: str,
    source_url: str | None = None,
    token_id: str | None = None,
) -> SkillDoc:
    """Create the skill or add a version. A token's save never moves what Delegate uses, and
    a skill a token creates starts with Delegate off."""
    starter = (
        await db.execute(
            select(Skill.id).where(Skill.owner_id.is_(None), Skill.name == parsed.name)
        )
    ).first()
    if starter:
        raise SkillError("That name is taken by one of Zerolag's skills.")
    skill = (
        await db.execute(select(Skill).where(Skill.owner_id == owner_id, Skill.name == parsed.name))
    ).scalar_one_or_none()
    author = "token" if token_id else "owner"
    if skill is None:
        skill = Skill(
            owner_id=owner_id,
            name=parsed.name,
            description=parsed.description,
            source=source,
            source_url=source_url,
        )
        db.add(skill)
        await db.flush()
        number = 1
        if token_id:
            db.add(SkillPref(owner_id=owner_id, skill_id=skill.id, delegate_enabled=False))
    else:
        last = await _latest(db, skill.id)
        number = (last.version if last else 0) + 1
        skill.description = parsed.description
        skill.updated_at = datetime.now(UTC)
        if source_url:
            skill.source_url = source_url
    v = SkillVersion(
        skill_id=skill.id,
        version=number,
        description=parsed.description,
        body=parsed.body,
        files=dict(parsed.files),
        license=parsed.license,
        author=author,
        token_id=token_id,
    )
    db.add(v)
    await db.flush()
    if not token_id:
        pref = await _pref(db, owner_id, skill.id)
        if pref is not None and pref.delegate_version is not None:
            pref.delegate_version = number
    return _doc(skill, v)


async def _pinning_agents(db: AsyncSession, owner_id: str, name: str) -> list[str]:
    latest = (
        select(PrdVersion.project_id, func.max(PrdVersion.version).label("v"))
        .where(PrdVersion.owner_id == owner_id)
        .group_by(PrdVersion.project_id)
        .subquery()
    )
    q = (
        select(Project.title, PrdVersion.data)
        .join(PrdVersion, PrdVersion.project_id == Project.id)
        .join(
            latest,
            (latest.c.project_id == PrdVersion.project_id) & (latest.c.v == PrdVersion.version),
        )
        .order_by(Project.title)
    )
    titles = []
    for title, data in (await db.execute(q)).all():
        refs: list[Any] = (data or {}).get("skills") or []
        if any(isinstance(r, dict) and r.get("name") == name for r in refs):
            titles.append(title)
    return titles


async def delete(db: AsyncSession, owner_id: str, name: str) -> None:
    skill = (
        await db.execute(select(Skill).where(Skill.owner_id == owner_id, Skill.name == name))
    ).scalar_one_or_none()
    if skill is None:
        raise SkillError("There's no such skill in your library.")
    pinned = await _pinning_agents(db, owner_id, name)
    if pinned:
        raise SkillError(f"Remove it from these agents first: {', '.join(pinned)}.")
    # a share names the skill without a foreign key: it goes with it
    await db.execute(sql_delete(Share).where(Share.kind == "skill", Share.thing_id == skill.id))
    await db.delete(skill)
    await db.flush()


async def accept_for_delegate(db: AsyncSession, owner_id: str, name: str, version: int) -> None:
    skill = await get(db, owner_id, name)
    if skill is None or await db.get(SkillVersion, (skill.id, version)) is None:
        raise SkillError("This skill isn't available.")
    pref = await _pref_for_write(db, owner_id, skill.id)
    pref.delegate_version = version
    await db.flush()


async def set_delegate_enabled(db: AsyncSession, owner_id: str, name: str, enabled: bool) -> None:
    skill = await get(db, owner_id, name)
    if skill is None:
        raise SkillError("This skill isn't available.")
    pref = await _pref_for_write(db, owner_id, skill.id)
    pref.delegate_enabled = enabled
    await db.flush()


async def delegate_doc(db: AsyncSession, owner_id: str, skill: Skill) -> SkillDoc | None:
    """The version Delegate uses, or None when Delegate can't use the skill."""
    pref = await _pref(db, owner_id, skill.id)
    if pref is not None and not pref.delegate_enabled:
        return None
    if pref is not None and pref.delegate_version is not None:
        v = await db.get(SkillVersion, (skill.id, pref.delegate_version))
    else:
        v = await _latest(db, skill.id, ("owner", "zerolag"))
    return _doc(skill, v) if v else None


async def touch(db: AsyncSession, owner_id: str, skill_id: str) -> None:
    pref = await _pref_for_write(db, owner_id, skill_id)
    pref.last_used_at = datetime.now(UTC)
    await db.flush()


async def sync_starters(db: AsyncSession, root: Path) -> int:
    """Read `root/*/SKILL.md` (and reference files); add a version where the text changed."""
    if not root.is_dir():
        return 0
    added = 0
    for folder in sorted(p for p in root.iterdir() if p.is_dir()):
        if not (folder / "SKILL.md").is_file():
            continue
        files = {
            str(p.relative_to(folder)): p.read_bytes() for p in folder.rglob("*") if p.is_file()
        }
        parsed = parse_folder(files)
        skill = (
            await db.execute(
                select(Skill).where(Skill.owner_id.is_(None), Skill.name == parsed.name)
            )
        ).scalar_one_or_none()
        last = None
        if skill is None:
            skill = Skill(
                owner_id=None, name=parsed.name, description=parsed.description, source="zerolag"
            )
            db.add(skill)
            await db.flush()
        else:
            last = await _latest(db, skill.id)
        if last and (last.description, last.body, last.files or {}, last.license) == (
            parsed.description,
            parsed.body,
            parsed.files,
            parsed.license,
        ):
            continue
        skill.description = parsed.description
        skill.updated_at = datetime.now(UTC)
        db.add(
            SkillVersion(
                skill_id=skill.id,
                version=(last.version if last else 0) + 1,
                description=parsed.description,
                body=parsed.body,
                files=dict(parsed.files),
                license=parsed.license,
                author="zerolag",
            )
        )
        await db.flush()
        added += 1
    return added
