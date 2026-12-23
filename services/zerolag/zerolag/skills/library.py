"""The skill library: save, read, resolve versions, delete, Delegate's use, starter sync.

A person's library is their own skills, Zerolag's, and the skills colleagues share with them
(Level 10: who a share reaches is decided in `orgs.access`, read on every call). A name the
person owns wins over a shared skill of that name. A shared skill is found by its owner
(`skill_owner`); without one a name means the person's own or Zerolag's, then the first one
shared with them."""

from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import delete as sql_delete
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.accounts.models import User
from zerolag.builder.models import PrdVersion, Project
from zerolag.orgs.access import share_level, visible_ids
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
    skill_id: str = ""


@dataclass(frozen=True)
class Entry:
    """A skill in a person's library and what they may do with it: `level` is "owner" (their
    own), "zerolag" (a starter), or the share's "edit" or "use"; `shared_by` is the owner's
    email for a shared skill."""

    skill: Skill
    level: str
    shared_by: str | None = None

    @property
    def name(self) -> str:
        return self.skill.name

    @property
    def shared(self) -> bool:
        return self.level in ("use", "edit")


def pin_owner(ref: dict[str, Any]) -> str | None:
    """Whose skill a stored pin names: a colleague's id, or None for the agent owner's own
    (or Zerolag's)."""
    owner = ref.get("ownerId")
    return owner if isinstance(owner, str) and owner else None


def _doc(skill: Skill, v: SkillVersion) -> SkillDoc:
    return SkillDoc(
        name=skill.name,
        description=v.description,
        version=v.version,
        body=v.body,
        files=dict(v.files or {}),
        source=skill.source,
        skill_id=skill.id,
    )


async def _latest(db: AsyncSession, skill_id: str, authors: tuple[str, ...] | None = None):
    """The newest version; with `authors`, the newest of theirs that no co-editor saved (the
    owner's own say-so: a co-editor's version, like a token's, waits to be accepted)."""
    q = select(SkillVersion).where(SkillVersion.skill_id == skill_id)
    if authors:
        q = q.where(SkillVersion.author.in_(authors), SkillVersion.editor_id.is_(None))
    return (await db.execute(q.order_by(SkillVersion.version.desc()).limit(1))).scalar_one_or_none()


async def get(
    db: AsyncSession, owner_id: str, name: str, skill_owner: str | None = None
) -> Skill | None:
    """The owner's skill of that name, else Zerolag's (the owner's name can't clash). With
    `skill_owner` (someone else): that person's skill of that name, only while it is shared
    with the owner now."""
    if skill_owner is not None and skill_owner != owner_id:
        entry = await find(db, owner_id, name, skill_owner)
        return entry.skill if entry is not None else None
    q = select(Skill).where(
        Skill.name == name, or_(Skill.owner_id == owner_id, Skill.owner_id.is_(None))
    )
    rows = (await db.execute(q)).scalars().all()
    return next((r for r in rows if r.owner_id == owner_id), rows[0] if rows else None)


async def _shared(db: AsyncSession, person_id: str, name: str | None = None) -> list[Entry]:
    """The skills shared with the person now (not their own), by name then owner email."""
    person = await db.get(User, person_id)
    if person is None:
        return []
    levels = await visible_ids(db, person, "skill")
    if not levels:
        return []
    q = (
        select(Skill, User.email)
        .join(User, User.id == Skill.owner_id)
        .where(Skill.id.in_(list(levels)))
        .order_by(Skill.name, User.email, Skill.id)
    )
    if name is not None:
        q = q.where(Skill.name == name)
    return [Entry(skill, levels[skill.id], email) for skill, email in (await db.execute(q)).all()]


async def find(
    db: AsyncSession, person_id: str, name: str, skill_owner: str | None = None
) -> Entry | None:
    """The skill of that name in the person's library. With `skill_owner`: that person's
    (their own, or one shared with them now). Without: their own, else Zerolag's, else the
    first one shared with them."""
    if skill_owner is not None and skill_owner != person_id:
        skill = (
            await db.execute(select(Skill).where(Skill.owner_id == skill_owner, Skill.name == name))
        ).scalar_one_or_none()
        if skill is None:  # handed over since the pin was made: it follows the skill
            skill = await _handed_over(db, skill_owner, name)
        person = await db.get(User, person_id)
        if skill is None or person is None or skill.owner_id is None:
            return None
        if skill.owner_id == person_id:  # handed over to the person themselves
            return Entry(skill, "owner")
        level = await share_level(db, person, "skill", skill.owner_id, skill.id)
        if level not in ("use", "edit"):
            return None
        return Entry(
            skill, level, await db.scalar(select(User.email).where(User.id == skill.owner_id))
        )
    skill = await get(db, person_id, name)
    if skill is not None:
        return Entry(skill, "owner" if skill.owner_id else "zerolag")
    shared = await _shared(db, person_id, name)
    return shared[0] if shared else None


async def _handed_over(db: AsyncSession, previous_owner: str, name: str) -> Skill | None:
    """The skill `previous_owner` had under `name` and an organisation admin handed to a
    colleague (`orgs.handover`), the latest one when that happened more than once."""
    return await db.scalar(
        select(Skill)
        .where(Skill.previous_owner_id == previous_owner, Skill.previous_name == name)
        .order_by(Skill.updated_at.desc(), Skill.id)
        .limit(1)
    )


async def shared_named(db: AsyncSession, person_id: str, name: str) -> list[Entry]:
    """Every skill of that name shared with the person now."""
    return await _shared(db, person_id, name)


async def visible(db: AsyncSession, owner_id: str) -> list[Entry]:
    """The person's library: their own skills, Zerolag's, and those shared with them (a
    shared skill named like one of their own is left out: their own wins)."""
    q = (
        select(Skill)
        .where(or_(Skill.owner_id == owner_id, Skill.owner_id.is_(None)))
        .order_by(Skill.name)
    )
    entries = [
        Entry(s, "owner" if s.owner_id else "zerolag") for s in (await db.execute(q)).scalars()
    ]
    names = {e.name for e in entries}
    entries += [e for e in await _shared(db, owner_id) if e.name not in names]
    return sorted(entries, key=lambda e: (e.name, e.shared_by or ""))


async def resolve(
    db: AsyncSession,
    owner_id: str,
    name: str,
    version: int | None,
    skill_owner: str | None = None,
) -> SkillDoc | None:
    """The skill's text at that version (None: the latest). With `skill_owner`, the skill is
    that person's and is read only while it is shared with `owner_id`."""
    skill = await get(db, owner_id, name, skill_owner)
    if skill is None:
        return None
    if version is None:
        v = await _latest(db, skill.id)
    else:
        v = await db.get(SkillVersion, (skill.id, version))
    return _doc(skill, v) if v else None


async def _pref(db: AsyncSession, owner_id: str, skill_id: str) -> SkillPref | None:
    return await db.get(SkillPref, (owner_id, skill_id))


async def _pref_for_write(db: AsyncSession, owner_id: str, skill: Skill) -> SkillPref:
    """The person's preferences for the skill, made when missing: Delegate on for their own
    and Zerolag's, off for a colleague's (it waits for them to turn it on)."""
    pref = await _pref(db, owner_id, skill.id)
    if pref is None:
        pref = SkillPref(
            owner_id=owner_id,
            skill_id=skill.id,
            delegate_enabled=skill.owner_id in (None, owner_id),
        )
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
    editor_id: str | None = None,
) -> SkillDoc:
    """Create the skill or add a version. A token's save never moves what Delegate uses, and
    a skill a token creates starts with Delegate off. `editor_id`: a colleague with an edit
    share saving a new version of the owner's skill (never creating one); the version is
    marked as theirs, and only their own Delegate choice moves with it."""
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
    editor = editor_id if editor_id != owner_id else None
    if skill is None:
        if editor is not None:
            raise SkillError("There's no such skill in your library.")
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
        editor_id=editor,
    )
    db.add(v)
    await db.flush()
    if not token_id:
        pref = await _pref(db, editor or owner_id, skill.id)
        if pref is not None and pref.delegate_version is not None:
            pref.delegate_version = number
    return _doc(skill, v)


def pins_own_skill(ref: Any, name: str) -> bool:
    """A stored pin names the agent owner's own skill (or Zerolag's) of that name."""
    return isinstance(ref, dict) and ref.get("name") == name and pin_owner(ref) is None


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
        if any(pins_own_skill(r, name) for r in refs):
            titles.append(title)
    return titles


async def delete(db: AsyncSession, owner_id: str, name: str) -> None:
    """Delete the owner's skill (with its shares). Agents of colleagues it was shared with
    that pin it skip it from their next run, as after a withdrawn share."""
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


async def accept_for_delegate(
    db: AsyncSession, owner_id: str, name: str, version: int, skill_owner: str | None = None
) -> None:
    entry = await find(db, owner_id, name, skill_owner)
    if entry is None or await db.get(SkillVersion, (entry.skill.id, version)) is None:
        raise SkillError("This skill isn't available.")
    pref = await _pref_for_write(db, owner_id, entry.skill)
    pref.delegate_version = version
    await db.flush()


async def set_delegate_enabled(
    db: AsyncSession, owner_id: str, name: str, enabled: bool, skill_owner: str | None = None
) -> None:
    """Turn the skill on or off for the person's Delegate. Turning a colleague's skill on
    takes its latest text: a later version waits for them to accept it."""
    entry = await find(db, owner_id, name, skill_owner)
    if entry is None:
        raise SkillError("This skill isn't available.")
    pref = await _pref_for_write(db, owner_id, entry.skill)
    pref.delegate_enabled = enabled
    if enabled and entry.shared and pref.delegate_version is None:
        latest = await _latest(db, entry.skill.id)
        pref.delegate_version = latest.version if latest else None
    await db.flush()


async def delegate_doc(db: AsyncSession, owner_id: str, skill: Skill) -> SkillDoc | None:
    """The version Delegate uses, or None when Delegate can't use the skill. A colleague's
    skill (the caller checked it is shared with the person) is used only once turned on."""
    pref = await _pref(db, owner_id, skill.id)
    shared = skill.owner_id not in (None, owner_id)
    if (pref is None and shared) or (pref is not None and not pref.delegate_enabled):
        return None
    if pref is not None and pref.delegate_version is not None:
        v = await db.get(SkillVersion, (skill.id, pref.delegate_version))
    else:
        v = await _latest(db, skill.id, ("owner", "zerolag"))
    return _doc(skill, v) if v else None


async def touch(db: AsyncSession, owner_id: str, skill_id: str) -> None:
    skill = await db.get(Skill, skill_id)
    if skill is None:
        return
    pref = await _pref_for_write(db, owner_id, skill)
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
