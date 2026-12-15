"""/api/projects/{id}/build and /rebuild: the latest build's progress, and Try again.

Through `Agent`: the owner or a collaborator; anyone else gets a 404.
"""

from typing import Any

from fastapi import APIRouter, HTTPException, Request

from zerolag.builder.routes import CurrentUser, Json, draft
from zerolag.builder.tools import latest_version
from zerolag.employees.plan import EMPLOYEE
from zerolag.generate.build import (
    NOT_REBUILDABLE_MESSAGE,
    REBUILD_STATES,
    BuildConflict,
    build_running,
    build_summary,
    busy_message,
    latest_build,
    plan_template_rebuild,
    start_build,
)
from zerolag.proxy.limits import for_collaborator
from zerolag.sharing.access import Agent, actor_of

router = APIRouter(prefix="/api/projects", tags=["builds"])

EMPLOYEE_NOT_REBUILDABLE = "An AI employee isn't built, so there's nothing to rebuild."


@router.get("/{project_id}/build")
async def get_build(access: Agent) -> dict[str, Any]:
    db, project = access.scope.db, access.project
    build = await latest_build(db, project.id)
    if build is None:
        raise HTTPException(status_code=404, detail="Not found")
    out = {**(await build_summary(db, project.id) or {}), "round": build.round}
    if access.role == "collaborator":  # the owner's spending refusal stays theirs
        out["error"] = for_collaborator(out.get("error"))
    return out


@router.post("/{project_id}/rebuild")
async def rebuild(
    _user: CurrentUser, _json: Json, access: Agent, request: Request
) -> dict[str, Any]:
    db, project = access.scope.db, access.project
    await db.refresh(project, with_for_update=True)  # a second rebuild waits, then sees building
    if build_running(project.id) or project.status == "building":
        raise HTTPException(status_code=409, detail=busy_message(project.id))
    latest = await latest_version(db, project.id)
    if latest is not None and latest.data.get("template") == EMPLOYEE:
        raise HTTPException(status_code=409, detail=EMPLOYEE_NOT_REBUILDABLE)
    if project.status not in REBUILD_STATES or latest is None or latest.approved_at is None:
        raise HTTPException(status_code=409, detail=NOT_REBUILDABLE_MESSAGE)
    try:
        await start_build(request.app, db, project, latest.version, actor=actor_of(access))
    except BuildConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return await draft(db, project, access.role == "collaborator")


@router.post("/{project_id}/rebuild-template")
async def rebuild_template(
    _user: CurrentUser, _json: Json, access: Agent, request: Request
) -> dict[str, Any]:
    """Re-render the current version's prompt and test cases on the current template. No
    builder model call."""
    db, project = access.scope.db, access.project
    await db.refresh(project, with_for_update=True)
    if build_running(project.id) or project.status == "building":
        raise HTTPException(status_code=409, detail=busy_message(project.id))
    latest = await latest_version(db, project.id)
    if latest is not None and latest.data.get("template") == EMPLOYEE:
        raise HTTPException(status_code=409, detail=EMPLOYEE_NOT_REBUILDABLE)
    if project.status not in REBUILD_STATES or latest is None or latest.approved_at is None:
        raise HTTPException(status_code=409, detail=NOT_REBUILDABLE_MESSAGE)
    try:
        slots, warning, prd_version = await plan_template_rebuild(db, project.id)
        await start_build(request.app, db, project, prd_version, slots, actor=actor_of(access))
    except BuildConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    out = await draft(db, project, access.role == "collaborator")
    return {**out, "warning": warning} if warning else out
