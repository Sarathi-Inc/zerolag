"""The Studio's skills API: the person's library, Zerolag's starter skills, upload and import.

A person's library is their own skills, Zerolag's, and those colleagues share with them now
(labelled with the owner's email; `?owner=<id>` picks a shared skill whose name clashes). A
skill of anyone else's is a 404, also one an agent they use pins. A shared skill can be read,
copied and switched for their Delegate; an edit share also changes it. Deleting and sharing
stay the owner's. Zerolag's own skills can be copied and switched for Delegate, never
changed. Writes are committed before the response is sent."""

from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from zerolag.accounts.deps import Db, current_user
from zerolag.accounts.models import User
from zerolag.assistant.routes import session_only
from zerolag.builder.models import PrdVersion, Project
from zerolag.builder.prd import SkillRef
from zerolag.http import require_json
from zerolag.outside.models import PersonalToken
from zerolag.sharing.access import AgentAccess, owner_only_access, payer_id_of
from zerolag.skills import attach, library, manage
from zerolag.skills.format import ParsedSkill, SkillError
from zerolag.skills.manage import (
    NO_FILE,
    NO_SKILL,
    OWNER_ONLY,
    STARTER_LOCKED,
    TOO_LARGE_UPLOAD,
    UPLOAD_LIMIT,
    SkillEdit,
    SkillIn,
)
from zerolag.skills.models import Skill, SkillPref, SkillVersion

NOT_IMPORTED = "This skill wasn't imported from a link, so there's nothing to check."

router = APIRouter(prefix="/api/skills", tags=["skills"], dependencies=[Depends(session_only)])
Json = Depends(require_json)
Owner = Annotated[User, Depends(current_user)]
# A shared skill's owner, when the person's library has more than one of that name.
SkillOwner = Annotated[str | None, Query(alias="owner", max_length=64)]


class UrlIn(BaseModel):
    url: str = Field(max_length=500)


class CopyIn(BaseModel):
    new_name: str = Field(max_length=200)


class EnabledIn(BaseModel):
    enabled: bool


class AcceptIn(BaseModel):
    version: int = Field(ge=1)


def _iso(dt: datetime | None) -> str | None:
    return None if dt is None else dt.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _refuse(exc: SkillError, status: int = 422) -> HTTPException:
    return HTTPException(status_code=status, detail=str(exc))


async def _found(db: Db, owner: User, name: str, skill_owner: str | None = None) -> library.Entry:
    """The skill in the person's library (their own, Zerolag's, or shared with them now)."""
    entry = await library.find(db, owner.id, name, skill_owner)
    if entry is None:
        raise HTTPException(404, NO_SKILL)
    return entry


async def _own_or_starter(db: Db, owner: User, name: str, skill_owner: str | None = None) -> Skill:
    return (await _found(db, owner, name, skill_owner)).skill


async def _editable(db: Db, owner: User, name: str, skill_owner: str | None = None) -> Skill:
    try:
        return await manage.editable(db, owner.id, name, skill_owner)
    except manage.SkillMissing as exc:
        raise _refuse(exc, 404) from None
    except manage.SkillLocked as exc:
        raise _refuse(exc, 403) from None


async def _own(db: Db, owner: User, name: str) -> Skill:
    """The person's own skill: deleting it is theirs alone."""
    entry = await _found(db, owner, name)
    if entry.level == "zerolag":
        raise HTTPException(403, STARTER_LOCKED)
    if entry.level != "owner":
        raise HTTPException(403, OWNER_ONLY)
    return entry.skill


def _key(skill: Skill, person_id: str) -> tuple[str | None, str]:
    """How the person's pins name the skill: (a colleague's id or None, name)."""
    return (skill.owner_id if skill.owner_id not in (None, person_id) else None, skill.name)


async def _used_by(db: Db, owner_id: str) -> dict[tuple[str | None, str], list[dict[str, Any]]]:
    """Each pinned skill (see `_key`) -> the owner's agents whose latest plan pins it."""
    latest = (
        select(PrdVersion.project_id, func.max(PrdVersion.version).label("v"))
        .where(PrdVersion.owner_id == owner_id)
        .group_by(PrdVersion.project_id)
        .subquery()
    )
    q = (
        select(Project.id, Project.title, PrdVersion.data)
        .join(PrdVersion, PrdVersion.project_id == Project.id)
        .join(
            latest,
            (latest.c.project_id == PrdVersion.project_id) & (latest.c.v == PrdVersion.version),
        )
        .order_by(Project.title)
    )
    out: dict[tuple[str | None, str], list[dict[str, Any]]] = {}
    for agent_id, title, data in (await db.execute(q)).all():
        for ref in (data or {}).get("skills") or []:
            if isinstance(ref, dict) and isinstance(ref.get("name"), str):
                out.setdefault((library.pin_owner(ref), ref["name"]), []).append(
                    {"agent_id": agent_id, "title": title, "version": ref.get("version")}
                )
    return out


async def _versions(db: Db, skill: Skill) -> list[SkillVersion]:
    q = (
        select(SkillVersion)
        .where(SkillVersion.skill_id == skill.id)
        .order_by(SkillVersion.version.desc())
    )
    return list((await db.execute(q)).scalars())


def _delegate_version(
    versions: list[SkillVersion], pref: SkillPref | None, shared: bool = False
) -> int:
    """The version Delegate uses (0: none, a skill only a token has written, or a
    colleague's skill not turned on)."""
    if pref is not None and pref.delegate_version is not None:
        return pref.delegate_version
    if shared:
        return 0
    return next((v.version for v in versions if _owners_own(v)), 0)


def _owners_own(v: SkillVersion) -> bool:
    """A version the skill's owner (or Zerolag) wrote in the Studio: not a token's, not a
    co-editor's."""
    return v.author in ("owner", "zerolag") and v.editor_id is None


def _pending(
    versions: list[SkillVersion], pref: SkillPref | None, shared: bool = False
) -> int | None:
    """A newer version waiting for the person to accept: one a token or a co-editor wrote,
    or, for a colleague's skill they turned on, any later version."""
    used = _delegate_version(versions, pref, shared)
    if shared and not used:
        return None
    newer = [v.version for v in versions if (shared or not _owners_own(v)) and v.version > used]
    return max(newer) if newer else None


def _delegate_enabled(entry: library.Entry, pref: SkillPref | None) -> bool:
    if pref is None:
        return not entry.shared  # a colleague's skill waits to be turned on
    return pref.delegate_enabled


def _sharing(entry: library.Entry) -> dict[str, Any]:
    """Whose skill it is and what the person may do with it."""
    return {
        "level": entry.level,
        "owner_id": entry.skill.owner_id if entry.shared else None,
        "shared_by": entry.shared_by,
    }


async def _prefs(db: Db, owner_id: str) -> dict[str, SkillPref]:
    rows = (await db.execute(select(SkillPref).where(SkillPref.owner_id == owner_id))).scalars()
    return {p.skill_id: p for p in rows}


def _text(skill: Skill, v: SkillVersion) -> dict[str, Any]:
    return {
        "name": skill.name,
        "description": v.description,
        "source": skill.source,
        "source_url": skill.source_url,
        "version": v.version,
        "body": v.body,
        "files": dict(v.files or {}),
        "license": v.license,
    }


def _preview(parsed: ParsedSkill, url: str | None = None) -> dict[str, Any]:
    return {
        "name": parsed.name,
        "description": parsed.description,
        "body": parsed.body,
        "files": dict(parsed.files),
        "license": parsed.license,
        "source_url": url,
    }


@router.get("")
async def list_skills(db: Db, owner: Owner) -> list[dict[str, Any]]:
    entries = await library.visible(db, owner.id)
    prefs = await _prefs(db, owner.id)
    used = await _used_by(db, owner.id)
    out = []
    for entry in entries:
        skill = entry.skill
        versions = await _versions(db, skill)
        if not versions:
            continue
        pref = prefs.get(skill.id)
        out.append(
            {
                "name": skill.name,
                "description": skill.description,
                "source": skill.source,
                "version": versions[0].version,
                "delegate_enabled": _delegate_enabled(entry, pref),
                "used_by": len(used.get(_key(skill, owner.id), [])) if skill.owner_id else 0,
                "pending_token_version": _pending(versions, pref, entry.shared),
                **_sharing(entry),
            }
        )
    return out


@router.get("/{name}")
async def get_skill(
    name: str, db: Db, owner: Owner, skill_owner: SkillOwner = None
) -> dict[str, Any]:
    entry = await _found(db, owner, name, skill_owner)
    skill = entry.skill
    versions = await _versions(db, skill)
    if not versions:
        raise HTTPException(404, NO_SKILL)
    pref = (await _prefs(db, owner.id)).get(skill.id)
    # Token names are their owner's: a colleague sees only that a token wrote a version.
    mine = [v.token_id for v in versions if v.token_id]
    tokens = {
        t.id: t.name
        for t in (
            await db.execute(
                select(PersonalToken).where(
                    PersonalToken.id.in_(mine), PersonalToken.owner_id == owner.id
                )
            )
        ).scalars()
    }
    editor_ids = {v.editor_id for v in versions if v.editor_id}
    editors = (
        dict((await db.execute(select(User.id, User.email).where(User.id.in_(editor_ids)))).all())
        if editor_ids
        else {}
    )
    used = (await _used_by(db, owner.id)).get(_key(skill, owner.id), []) if skill.owner_id else []
    return {
        **_text(skill, versions[0]),
        **_sharing(entry),
        "delegate_enabled": _delegate_enabled(entry, pref),
        "delegate_version": _delegate_version(versions, pref, entry.shared) or None,
        "pending_token_version": _pending(versions, pref, entry.shared),
        "versions": [
            {
                "version": v.version,
                "author": v.author,
                "editor": editors.get(v.editor_id) if v.editor_id else None,
                "token_name": tokens.get(v.token_id) if v.token_id else None,
                "created_at": _iso(v.created_at),
            }
            for v in versions
        ],
        "used_by": used,
    }


@router.get("/{name}/versions/{version}")
async def get_version(
    name: str, version: str, db: Db, owner: Owner, skill_owner: SkillOwner = None
) -> dict[str, Any]:
    skill = await _own_or_starter(db, owner, name, skill_owner)
    v = await db.get(SkillVersion, (skill.id, int(version))) if version.isdigit() else None
    if v is None:
        raise HTTPException(404, NO_SKILL)
    return _text(skill, v)


@router.post("", status_code=201, dependencies=[Json])
async def create_skill(body: SkillIn, db: Db, owner: Owner) -> dict[str, Any]:
    try:
        parsed = manage.build_parsed(
            body.name, body.description, body.body, body.files, body.license
        )
        existing = await library.get(db, owner.id, parsed.name)
        if existing is not None and existing.owner_id is not None:
            raise SkillError("You already have a skill with that name.")
        doc = await library.save(db, owner.id, parsed, source="yours")
    except SkillError as exc:
        await db.rollback()
        raise _refuse(exc) from None
    await db.commit()
    return {"name": doc.name, "version": doc.version}


async def require_multipart(request: Request, _user: Owner) -> None:
    kind = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if kind != "multipart/form-data":
        raise HTTPException(415, "Content-Type must be multipart/form-data")
    length = request.headers.get("content-length", "")
    if not length.isdigit() or int(length) > UPLOAD_LIMIT + 1024 * 1024:
        raise HTTPException(413, TOO_LARGE_UPLOAD)


@router.post("/upload", status_code=201, dependencies=[Depends(require_multipart)])
async def upload_skill(file: UploadFile, db: Db, owner: Owner) -> dict[str, Any]:
    data = await file.read(UPLOAD_LIMIT + 1)
    if len(data) > UPLOAD_LIMIT:
        raise HTTPException(413, TOO_LARGE_UPLOAD)
    if not data:
        raise HTTPException(422, NO_FILE)
    try:
        parsed = manage.parse_upload(data, file.filename)
        await manage.check_collision(db, owner.id, parsed, source="yours")
        doc = await library.save(db, owner.id, parsed, source="yours")
    except SkillError as exc:
        await db.rollback()
        raise _refuse(exc) from None
    await db.commit()
    return {"name": doc.name, "version": doc.version}


async def _fetch(request: Request, url: str) -> ParsedSkill:
    return await manage.fetch_parsed(request.app.state, url)


@router.post("/import/preview", dependencies=[Json])
async def import_preview(body: UrlIn, request: Request, owner: Owner, db: Db) -> dict[str, Any]:
    try:
        parsed = await _fetch(request, body.url)
    except SkillError as exc:
        raise _refuse(exc) from None
    mine = await library.get(db, owner.id, parsed.name)
    return {**_preview(parsed, body.url.strip()), "exists": mine is not None}


@router.post("/import", status_code=201, dependencies=[Json])
async def import_skill(body: UrlIn, request: Request, db: Db, owner: Owner) -> dict[str, Any]:
    try:
        parsed = await _fetch(request, body.url)
        await manage.check_collision(db, owner.id, parsed, source="imported", url=body.url.strip())
        doc = await library.save(
            db, owner.id, parsed, source="imported", source_url=body.url.strip()
        )
    except SkillError as exc:
        await db.rollback()
        raise _refuse(exc) from None
    await db.commit()
    return {"name": doc.name, "version": doc.version, "license": parsed.license}


@router.post("/{name}/check-update", dependencies=[Json])
async def check_update(
    name: str, request: Request, db: Db, owner: Owner, skill_owner: SkillOwner = None
) -> dict[str, Any]:
    skill = await _editable(db, owner, name, skill_owner)
    if skill.source != "imported" or not skill.source_url:
        raise HTTPException(422, NOT_IMPORTED)
    try:
        parsed = await _fetch(request, skill.source_url)
    except SkillError as exc:
        raise _refuse(exc) from None
    if parsed.name != skill.name:
        raise HTTPException(422, "That link now holds a skill with a different name.")
    versions = await _versions(db, skill)
    cur = versions[0]
    changed = (cur.description, cur.body, cur.files or {}) != (
        parsed.description,
        parsed.body,
        parsed.files,
    )
    return {
        **_preview(parsed, skill.source_url),
        "changed": changed,
        "current_version": cur.version,
    }


@router.put("/{name}", dependencies=[Json])
async def edit_skill(
    name: str, body: SkillEdit, db: Db, owner: Owner, skill_owner: SkillOwner = None
) -> dict[str, Any]:
    """A new version: of the person's own skill, or of a colleague's shared with them at
    edit level (kept in the colleague's library, marked as the person's)."""
    skill = await _editable(db, owner, name, skill_owner)
    try:
        parsed = manage.build_parsed(
            skill.name, body.description, body.body, body.files, body.license
        )
        assert skill.owner_id is not None  # `_editable` refuses Zerolag's
        doc = await library.save(
            db, skill.owner_id, parsed, source=skill.source, editor_id=owner.id
        )
    except SkillError as exc:
        await db.rollback()
        raise _refuse(exc) from None
    await db.commit()
    return {"name": doc.name, "version": doc.version}


@router.post("/{name}/copy", status_code=201, dependencies=[Json])
async def copy_skill(
    name: str, body: CopyIn, db: Db, owner: Owner, skill_owner: SkillOwner = None
) -> dict[str, Any]:
    skill = await _own_or_starter(db, owner, name, skill_owner)
    versions = await _versions(db, skill)
    if not versions:
        raise HTTPException(404, NO_SKILL)
    v = versions[0]
    try:
        parsed = manage.build_parsed(
            body.new_name, v.description, v.body, dict(v.files or {}), v.license
        )
        if await library.get(db, owner.id, parsed.name) is not None:
            raise SkillError("You already have a skill with that name.")
        doc = await library.save(db, owner.id, parsed, source="yours")
    except SkillError as exc:
        await db.rollback()
        raise _refuse(exc) from None
    await db.commit()
    return {"name": doc.name, "version": doc.version}


@router.put("/{name}/delegate", dependencies=[Json])
async def set_delegate(
    name: str, body: EnabledIn, db: Db, owner: Owner, skill_owner: SkillOwner = None
) -> dict[str, bool]:
    entry = await _found(db, owner, name, skill_owner)
    skill, by = entry.skill, entry.skill.owner_id if entry.shared else None
    try:
        await library.set_delegate_enabled(db, owner.id, name, body.enabled, by)
        if body.enabled:
            versions = await _versions(db, skill)
            pref = (await _prefs(db, owner.id)).get(skill.id)
            if versions and not _delegate_version(versions, pref, entry.shared):
                # Only a token has written this skill: turning Delegate on is the owner's
                # say-so for its latest text.
                await library.accept_for_delegate(db, owner.id, name, versions[0].version, by)
    except SkillError as exc:
        await db.rollback()
        raise _refuse(exc, 404) from None
    await db.commit()
    return {"enabled": body.enabled}


@router.post("/{name}/accept", dependencies=[Json])
async def accept_version(
    name: str, body: AcceptIn, db: Db, owner: Owner, skill_owner: SkillOwner = None
) -> dict[str, int]:
    entry = await _found(db, owner, name, skill_owner)
    by = entry.skill.owner_id if entry.shared else None
    try:
        await library.accept_for_delegate(db, owner.id, name, body.version, by)
    except SkillError as exc:
        await db.rollback()
        raise _refuse(exc, 404) from None
    await db.commit()
    return {"version": body.version}


@router.delete("/{name}", dependencies=[Json])
async def delete_skill(name: str, db: Db, owner: Owner) -> dict[str, bool]:
    await _own(db, owner, name)
    try:
        await library.delete(db, owner.id, name)
    except SkillError as exc:
        await db.rollback()
        raise _refuse(exc, 409) from None
    await db.commit()
    return {"ok": True}


agent_router = APIRouter(
    prefix="/api/agents/{project_id}", tags=["skills"], dependencies=[Depends(session_only)]
)


@agent_router.put("/skills", dependencies=[Json])
async def set_agent_skills(
    refs: list[SkillRef],
    request: Request,
    access: Annotated[AgentAccess, Depends(owner_only_access)],
) -> dict[str, int]:
    """Set the agent's skills (name and pinned version each): a new plan version, put live
    the way approving a plan change does. The owner only."""
    db = access.scope.db
    await db.refresh(access.project, with_for_update=True)
    try:
        version = await attach.set_skills(
            request.app, db, access.project, refs, payer_id=payer_id_of(access)
        )
    except attach.AttachError as exc:
        await db.rollback()
        raise HTTPException(exc.status, str(exc)) from None
    await db.commit()
    return {"version": version}
