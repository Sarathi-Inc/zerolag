"""/api/projects/{id}/build and /rebuild: the latest build's progress, and Try again.

Owner-scoped through `OwnerScope`: another person's project is a 404.
"""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request

from zerolag.builder.models import Project
from zerolag.builder.routes import Json, draft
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
from zerolag.scoped import OwnerScope, owner_scope

router = APIRouter(prefix="/api/projects", tags=["builds"])

EMPLOYEE_NOT_REBUILDABLE = "An AI employee isn't built, so there's nothing to rebuild."

Scope = Annotated[OwnerScope, Depends(owner_scope)]


@router.get("/{project_id}/build")
async def get_build(project_id: str, scope: Scope) -> dict[str, Any]:
    project = await scope.get(Project, project_id)
    build = await latest_build(scope.db, project.id)
    if build is None:
        raise HTTPException(status_code=404, detail="Not found")
    return {**(await build_summary(scope.db, project.id) or {}), "round": build.round}


@router.post("/{project_id}/rebuild")
async def rebuild(project_id: str, request: Request, scope: Scope, _json: Json) -> dict[str, Any]:
    db = scope.db
    project = await scope.get(Project, project_id)
    await db.refresh(project, with_for_update=True)  # a second rebuild waits, then sees building
    if build_running(project.id) or project.status == "building":
        raise HTTPException(status_code=409, detail=busy_message(project.id))
    latest = await latest_version(db, project.id)
    if latest is not None and latest.data.get("template") == EMPLOYEE:
        raise HTTPException(status_code=409, detail=EMPLOYEE_NOT_REBUILDABLE)
    if project.status not in REBUILD_STATES or latest is None or latest.approved_at is None:
        raise HTTPException(status_code=409, detail=NOT_REBUILDABLE_MESSAGE)
    try:
        await start_build(request.app, db, project, latest.version)
    except BuildConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return await draft(db, project)


@router.post("/{project_id}/rebuild-template")
async def rebuild_template(
    project_id: str, request: Request, scope: Scope, _json: Json
) -> dict[str, Any]:
    """Re-render the current version's prompt and test cases on the current template. No
    builder model call."""
    db = scope.db
    project = await scope.get(Project, project_id)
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
        await start_build(request.app, db, project, prd_version, slots)
    except BuildConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    out = await draft(db, project)
    return {**out, "warning": warning} if warning else out
