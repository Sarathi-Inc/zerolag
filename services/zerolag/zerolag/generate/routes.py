"""/api/projects/{id}/build and /rebuild: the latest build's progress, and Try again.

Through `Agent`: the owner or a collaborator; anyone else gets a 404.
"""

from typing import Any

from fastapi import APIRouter, HTTPException, Request

from zerolag.builder.change import latest_approved
from zerolag.builder.models import Project
from zerolag.builder.routes import CurrentUser, Json, agent_view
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
from zerolag.sharing.access import Agent, actor_id_of, actor_of, actor_user_id_of, payer_id_of
from zerolag.versions.store import current_build

router = APIRouter(prefix="/api/projects", tags=["builds"])

EMPLOYEE_NOT_REBUILDABLE = "An AI employee isn't built, so there's nothing to rebuild."


async def _plan_to_rebuild(db: Any, project: Project) -> int | None:
    """The plan version Try again builds: the current version's plan, else the latest approved
    one. A waiting draft or a failed change's plan is never rebuilt by mistake."""
    build = await current_build(db, project.id)
    if build is not None:
        return build.prd_version
    approved = await latest_approved(db, project.id)
    return approved.version if approved is not None else None


@router.get("/{project_id}/build")
async def get_build(access: Agent) -> dict[str, Any]:
    db, project = access.scope.db, access.project
    build = await latest_build(db, project.id)
    if build is None:
        raise HTTPException(status_code=404, detail="Not found")
    out = {**(await build_summary(db, project.id) or {}), "round": build.round}
    if access.role != "owner":  # the owner's spending refusal stays theirs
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
    version = await _plan_to_rebuild(db, project)
    if project.status not in REBUILD_STATES or version is None:
        raise HTTPException(status_code=409, detail=NOT_REBUILDABLE_MESSAGE)
    try:
        await start_build(
            request.app,
            db,
            project,
            version,
            actor=actor_of(access),
            actor_user_id=actor_user_id_of(access),
            actor_id=actor_id_of(access),
            payer_id=payer_id_of(access),
        )
    except BuildConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return await agent_view(access, request.app.state.settings, project)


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
    if (
        project.status not in REBUILD_STATES
        or latest is None
        or await _plan_to_rebuild(db, project) is None
    ):
        raise HTTPException(status_code=409, detail=NOT_REBUILDABLE_MESSAGE)
    try:
        slots, warning, prd_version = await plan_template_rebuild(db, project.id)
        await start_build(
            request.app,
            db,
            project,
            prd_version,
            slots,
            actor=actor_of(access),
            actor_user_id=actor_user_id_of(access),
            actor_id=actor_id_of(access),
            payer_id=payer_id_of(access),
        )
    except BuildConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    out = await agent_view(access, request.app.state.settings, project)
    return {**out, "warning": warning} if warning else out
