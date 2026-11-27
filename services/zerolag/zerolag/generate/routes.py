"""/api/projects/{id}/build and /rebuild: the latest build's progress, and Try again.

Owner-scoped through `OwnerScope`: another person's project is a 404.
"""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request

from zerolag.builder.models import Project
from zerolag.builder.routes import Json, draft
from zerolag.builder.tools import latest_version
from zerolag.generate.build import (
    BUILDING_MESSAGE,
    NOT_REBUILDABLE_MESSAGE,
    REBUILD_STATES,
    BuildConflict,
    build_running,
    latest_build,
    start_build,
)
from zerolag.scoped import OwnerScope, owner_scope

router = APIRouter(prefix="/api/projects", tags=["builds"])

Scope = Annotated[OwnerScope, Depends(owner_scope)]


@router.get("/{project_id}/build")
async def get_build(project_id: str, scope: Scope) -> dict[str, Any]:
    project = await scope.get(Project, project_id)
    build = await latest_build(scope.db, project.id)
    if build is None:
        raise HTTPException(status_code=404, detail="Not found")
    return {
        "status": build.status,
        "stages": build.stages,
        "cases": build.cases,
        "error": build.error,
        "round": build.round,
    }


@router.post("/{project_id}/rebuild")
async def rebuild(project_id: str, request: Request, scope: Scope, _json: Json) -> dict[str, Any]:
    db = scope.db
    project = await scope.get(Project, project_id)
    await db.refresh(project, with_for_update=True)  # a second rebuild waits, then sees building
    if build_running(project.id) or project.status == "building":
        raise HTTPException(status_code=409, detail=BUILDING_MESSAGE)
    latest = await latest_version(db, project.id)
    if project.status not in REBUILD_STATES or latest is None or latest.approved_at is None:
        raise HTTPException(status_code=409, detail=NOT_REBUILDABLE_MESSAGE)
    try:
        await start_build(request.app, db, project, latest.version)
    except BuildConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return await draft(db, project)
