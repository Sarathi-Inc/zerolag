"""`/v1` calls for the account's skills: list and read (`read`); create, upload (a SKILL.md or
a zip), import from a GitHub link and edit (`build`). Each runs the Studio's own rules
(`skills.manage`), saved as the token's: its version is authored "token", never moves what
Delegate uses, and a skill a token creates starts with Delegate off. A token never deletes a
skill or turns Delegate on, so those routes don't exist. Skill text is the owner's own, but a
token may have written it, so it comes back as untrusted data.

A token sees the skills colleagues share with its person at that person's level: listed and
read with the owner's email, changed only with an edit share (`?owner=<id>` picks one whose
name clashes)."""

from typing import Any

from fastapi import HTTPException
from pydantic import ValidationError
from starlette.datastructures import UploadFile

from zerolag.outside.keys import OutsideRefused
from zerolag.public_api import views
from zerolag.public_api.body import created, json_body
from zerolag.public_api.core import Ctx, call
from zerolag.skills import library, manage
from zerolag.skills.format import SkillError
from zerolag.skills.routes import _delegate_version, _pending, _prefs, _sharing, _versions

BAD_SKILL = (
    "A skill needs a name, a description and a body (all text), and may have files "
    "(file names to text) and a license."
)
BAD_EDIT = "An edit needs a description and a body (both text), and may have files and a license."
BAD_URL = "Give the link as `url`: a GitHub folder that holds a SKILL.md."
NEEDS_LENGTH = "Send the upload with a Content-Length header."
FORM_OVERHEAD = 1024 * 1024  # the form around the file
NEEDS_MULTIPART = "Send the skill as a multipart form with a `file` (a SKILL.md or a zip)."


def _skill_owner(ctx: Ctx) -> str | None:
    """`?owner=`: a shared skill's owner (`/mcp`'s requests carry no query)."""
    if not ctx.request.scope.get("query_string"):
        return None
    owner = ctx.request.query_params.get("owner")
    return owner[:64] if owner else None


def _refuse(exc: SkillError) -> OutsideRefused:
    if isinstance(exc, manage.SkillMissing):
        return OutsideRefused(404, str(exc))
    if isinstance(exc, manage.SkillLocked):
        return OutsideRefused(403, str(exc))
    return OutsideRefused(422, str(exc))


async def _saved(ctx: Ctx, work: Any) -> dict[str, Any]:
    try:
        doc = await work
    except SkillError as exc:
        raise _refuse(exc) from None
    return {"name": doc.name, "version": doc.version}


@call("GET", "/v1/skills", "skills_list", "read")
async def list_skills(ctx: Ctx) -> dict[str, Any]:
    """The skills in your library."""
    return await list_skills_view(ctx)


async def list_skills_view(ctx: Ctx) -> dict[str, Any]:
    db, owner = ctx.db, ctx.owner.id
    out = []
    for entry in await library.visible(db, owner):
        skill = entry.skill
        versions = await _versions(db, skill)
        if not versions:
            continue
        out.append(
            {
                "name": skill.name,
                "description": views.untrusted(skill.description),
                "source": skill.source,
                "version": versions[0].version,
                **_sharing(entry),
            }
        )
    return {"skills": out}


@call("GET", "/v1/skills/{name}", "skill_get", "read")
async def get_skill(ctx: Ctx, name: str) -> dict[str, Any]:
    """One skill in your library, with its instructions."""
    return await get_skill_view(ctx, name)


async def get_skill_view(ctx: Ctx, name: str) -> dict[str, Any]:
    db = ctx.db
    entry = await library.find(db, ctx.owner.id, name, _skill_owner(ctx))
    skill = entry.skill if entry is not None else None
    versions = await _versions(db, skill) if skill is not None else []
    if entry is None or skill is None or not versions:
        raise OutsideRefused(404, manage.NO_SKILL)
    pref = (await _prefs(db, ctx.owner.id)).get(skill.id)
    latest = versions[0]
    return {
        **_sharing(entry),
        "name": skill.name,
        "description": views.untrusted(latest.description),
        "source": skill.source,
        "version": latest.version,
        "body": views.untrusted(latest.body),
        "files": views.untrusted(dict(latest.files or {})),
        "license": views.untrusted(latest.license),
        "delegate_version": _delegate_version(versions, pref, entry.shared) or None,
        "pending_token_version": _pending(versions, pref, entry.shared),
        "versions": [{"version": v.version, "author": v.author} for v in versions],
    }


SKILL_CREATE_BODY = {
    "name": "text, up to 200 characters: the skill's name",
    "description": "text, up to 2,000 characters: when an agent should use it",
    "body": "text, up to 200,000 characters: its instructions, in Markdown",
    "files": "optional object of file name to text: the skill's other files",
    "license": "optional text, up to 200 characters",
}


@call("POST", "/v1/skills", "skill_create", "build", body=SKILL_CREATE_BODY)
async def create_skill(ctx: Ctx) -> Any:
    """Add a skill to your library."""
    body = await json_body(ctx.request, BAD_SKILL)
    return created(await create_skill_view(ctx, body), 201)


async def create_skill_view(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
    try:
        given = manage.SkillIn(**body)
    except (ValidationError, TypeError):
        raise OutsideRefused(422, BAD_SKILL) from None
    return await _saved(ctx, manage.create(ctx.db, ctx.owner.id, given, token_id=ctx.token.id))


SKILL_UPLOAD_BODY = {
    "file": "a multipart form file: a SKILL.md or a zip of its folder, up to 5 MB",
}


@call("POST", "/v1/skills/upload", "skill_upload", "build", body=SKILL_UPLOAD_BODY)
async def upload_skill(ctx: Ctx) -> Any:
    """Upload a skill (a SKILL.md or a zip) to your library."""
    # The body is read only here, after the token is checked, and only up to a declared size.
    length = ctx.request.headers.get("content-length", "")
    if not length.isdigit():
        raise OutsideRefused(411, NEEDS_LENGTH)
    if int(length) > manage.UPLOAD_LIMIT + FORM_OVERHEAD:
        raise OutsideRefused(413, manage.TOO_LARGE_UPLOAD)
    try:
        form = await ctx.request.form(
            max_files=1, max_fields=4, max_part_size=manage.UPLOAD_LIMIT + 1
        )
    except (HTTPException, AssertionError, ValueError):
        raise OutsideRefused(415, NEEDS_MULTIPART) from None
    file = form.get("file")
    if not isinstance(file, UploadFile):
        raise OutsideRefused(415, NEEDS_MULTIPART)
    data = await file.read(manage.UPLOAD_LIMIT + 1)
    if len(data) > manage.UPLOAD_LIMIT:
        raise OutsideRefused(413, manage.TOO_LARGE_UPLOAD)
    work = manage.upload(ctx.db, ctx.owner.id, data, file.filename, token_id=ctx.token.id)
    return created(await _saved(ctx, work), 201)


SKILL_IMPORT_BODY = {
    "url": "text, up to 500 characters: a GitHub folder that holds a SKILL.md",
}


@call("POST", "/v1/skills/import", "skill_import", "build", body=SKILL_IMPORT_BODY)
async def import_skill(ctx: Ctx) -> Any:
    """Import a skill from a GitHub folder that holds a SKILL.md."""
    body = await json_body(ctx.request, BAD_URL)
    return created(await import_skill_view(ctx, body.get("url")), 201)


async def import_skill_view(ctx: Ctx, url: Any) -> dict[str, Any]:
    if not isinstance(url, str) or not url.strip() or len(url) > 500:
        raise OutsideRefused(422, BAD_URL)
    state = ctx.request.app.state
    try:
        doc, parsed = await manage.import_link(
            ctx.db, ctx.owner.id, state, url, token_id=ctx.token.id
        )
    except SkillError as exc:
        raise _refuse(exc) from None
    return {"name": doc.name, "version": doc.version, "license": views.untrusted(parsed.license)}


SKILL_EDIT_BODY = {
    "description": "text, up to 2,000 characters: when an agent should use it",
    "body": "text, up to 200,000 characters: its instructions, in Markdown",
    "files": "optional object of file name to text: the skill's other files",
    "license": "optional text, up to 200 characters",
}


@call("PUT", "/v1/skills/{name}", "skill_edit", "build", body=SKILL_EDIT_BODY)
async def edit_skill(ctx: Ctx, name: str) -> dict[str, Any]:
    """Change a skill in your library; it becomes a new version."""
    body = await json_body(ctx.request, BAD_EDIT)
    return await edit_skill_view(ctx, name, body)


async def edit_skill_view(ctx: Ctx, name: str, body: dict[str, Any]) -> dict[str, Any]:
    try:
        given = manage.SkillEdit(**body)
    except (ValidationError, TypeError):
        raise OutsideRefused(422, BAD_EDIT) from None
    work = manage.edit(
        ctx.db, ctx.owner.id, name, given, token_id=ctx.token.id, skill_owner=_skill_owner(ctx)
    )
    return await _saved(ctx, work)


async def save_skill_view(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
    """`/mcp`'s skill_save: a new version when the account has a skill of that name (a
    Zerolag one is refused) or a colleague shares one with its person at edit level, else a
    new skill of their own."""
    name = body.get("name")
    existing = await library.find(ctx.db, ctx.owner.id, name) if isinstance(name, str) else None
    if existing is None or existing.level == "use":
        return await create_skill_view(ctx, body)
    rest = {k: v for k, v in body.items() if k != "name"}
    return await edit_skill_view(ctx, existing.name, rest)
