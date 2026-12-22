"""Setting an agent's skills from the Studio: a new plan version with the pinned skills, put
live the way the owner approving a plan change does it (no builder model call).

A built chat, io or task agent re-renders its stored slots as a new build beside the live
version; an AI employee moves to the new plan version."""

from datetime import UTC, datetime
from typing import Any

from fastapi import FastAPI
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.builder.change import is_built_agent, waiting_change
from zerolag.builder.loop import turn_running
from zerolag.builder.models import PrdVersion, Project
from zerolag.builder.prd import Prd, PrdView, SkillRef
from zerolag.builder.tools import _skill_refusal, _store_plan, is_employee, latest_version
from zerolag.employees.identity import activate
from zerolag.generate import build as build_mod
from zerolag.generate import templates
from zerolag.versions.store import current_build, current_version

BUSY = "Zerolag is working on this agent right now. Try again in a moment."
NOT_BUILT = "Skills can be set once the agent is built. Approve its plan first."
CHANGE_WAITING = "A change to this agent is waiting for approval. Approve or discard it first."
TEAM_LEAD = "A team lead's skills are changed in its chat."
NO_PACKAGE = "This agent has no stored build to update. Rebuild it first."


class AttachError(Exception):
    """The skills can't be set. `status` is the HTTP status; `str(exc)` a plain sentence."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


async def _stored_slots(db: AsyncSession, project_id: str) -> dict[str, str]:
    build = await current_build(db, project_id) or await build_mod.latest_build(db, project_id)
    if build is None:
        raise AttachError(409, NO_PACKAGE)
    files = await build_mod._stored_files(db, build.id, *templates.SLOT_PATHS)
    if len(files) != len(templates.SLOT_PATHS):
        raise AttachError(409, NO_PACKAGE)
    return {p: files[p] for p in templates.SLOT_PATHS}


async def _live_prd_version(db: AsyncSession, project_id: str, employee: bool) -> int | None:
    """The plan version the agent runs now (a revert can leave it behind the latest)."""
    if employee:
        version = await current_version(db, project_id)
        return None if version is None else version.prd_version
    build = await current_build(db, project_id)
    return None if build is None else build.prd_version


async def set_skills(
    app: FastAPI,
    db: AsyncSession,
    project: Project,
    refs: list[SkillRef],
    payer_id: str | None = None,
) -> int:
    """Store a new plan version whose skills are `refs` and put it live. Returns the new plan
    version. `payer_id`: the co-editor who set them: the build (or an AI employee's tests)
    that follows is on their account, kept on the plan version and the build (None: the
    owner's). Raises `AttachError` with a plain sentence."""
    if turn_running(project.id) or build_mod.build_running(project.id):
        raise AttachError(409, BUSY)
    employee = await is_employee(db, project.id)
    built = await is_built_agent(db, project)
    if not (built or (employee and project.status == "ready")):
        raise AttachError(409, NOT_BUILT)
    latest = await latest_version(db, project.id)
    if latest is None:
        raise AttachError(409, NOT_BUILT)
    if await waiting_change(db, project.id) is not None:
        raise AttachError(409, CHANGE_WAITING)
    if latest.data.get("team") is not None:
        raise AttachError(409, TEAM_LEAD)

    # The new plan builds on the plan the agent runs now: after a revert that is an older
    # version than the latest, and its fields (not the latest's) must carry over.
    live = await _live_prd_version(db, project.id, employee)
    base = latest
    if live is not None and live != latest.version:
        found = await db.scalar(
            select(PrdVersion).where(
                PrdVersion.project_id == project.id, PrdVersion.version == live
            )
        )
        base = found or latest
    if base.data.get("team") is not None:
        raise AttachError(409, TEAM_LEAD)
    view = PrdView.model_validate(base.data)
    try:
        prd = Prd.model_validate(
            {
                **view.model_dump(by_alias=True, include=set(Prd.model_fields)),
                "skills": [r.model_dump() for r in refs],
            }
        )
    except ValidationError as exc:
        if any(e["loc"][:1] == ("skills",) for e in exc.errors()):
            raise AttachError(
                422, "You can attach at most 20 skills to an agent, once each."
            ) from None
        raise AttachError(422, "This agent's plan couldn't be updated.") from None
    refused = await _skill_refusal(db, project, prd, base.data)
    if refused is not None:
        raise AttachError(422, refused.result)
    slots = None if employee else await _stored_slots(db, project.id)
    version = await _store_plan(db, project, prd, latest, app, False)
    await db.flush()
    row = await latest_version(db, project.id)
    assert row is not None and row.version == version
    row.approved_at = datetime.now(UTC)
    row.payer_id = payer_id

    if employee:
        await _activate(app, db, project, row)
    else:
        try:  # sets the build, commits, then builds in the background (the live version stays)
            await build_mod.start_build(
                app,
                db,
                project,
                version,
                slots,
                # only a co-editor has a payer today: their change is named on them
                actor="owner" if payer_id is None else "editor",
                keep_status=True,
                actor_id=payer_id,
                payer_id=payer_id,
            )
        except build_mod.BuildConflict as exc:
            await db.rollback()
            raise AttachError(409, str(exc)) from None
    return version


async def _activate(app: Any, db: AsyncSession, project: Project, row: PrdVersion) -> None:
    before = await current_version(db, project.id)
    payer_id = row.payer_id  # only a co-editor has a payer today: their change is named on them
    await activate(
        db,
        project,
        row.version,
        actor="owner" if payer_id is None else "editor",
        actor_id=payer_id,
    )
    after = await current_version(db, project.id)
    project.status = "ready"
    await db.commit()
    if before is not None and after is not None and after.id != before.id:
        await build_mod.close_proposals(app, project.id)
    if after is not None and (before is None or after.id != before.id):
        from zerolag.autonomy import pools  # pools run agents, which import this module

        pools.after_plan_version(
            app, project.id, project.owner_id, **({"payer_id": payer_id} if payer_id else {})
        )
