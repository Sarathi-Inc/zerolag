"""/api/projects/{id}/autonomy: an agent's self-improvement setting, its standing, and its
Hidden and Core tests.

Owner-scoped through `OwnerScope`: another person's project is a 404. Every write is committed
before the response is sent.
"""

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict

from zerolag.autonomy import pools
from zerolag.autonomy.store import AUTOMATIC_CLEAN_RELEASES, ensure_row
from zerolag.builder.models import Project
from zerolag.builder.routes import Json
from zerolag.connections.crypto import ConnectionsError
from zerolag.improve import gate
from zerolag.improve.anchors import MIN_ANCHORS, load_anchors
from zerolag.scoped import OwnerScope, owner_scope
from zerolag.versions import cases as saved
from zerolag.versions import runs
from zerolag.versions import store as versions_store

router = APIRouter(prefix="/api/projects", tags=["autonomy"])

Scope = Annotated[OwnerScope, Depends(owner_scope)]

NOT_AVAILABLE = "Long-running agents don't improve themselves yet."


async def _project(scope: OwnerScope, project_id: str) -> tuple[Project, dict[str, Any]]:
    project = await scope.get(Project, project_id)
    return project, await saved.plan_data(scope.db, project.id)


def _available(plan: dict[str, Any]) -> bool:
    return plan.get("template") in saved.SAVED_TEMPLATES


@router.post("/{project_id}/autonomy/prepare", status_code=202)
async def prepare(project_id: str, request: Request, scope: Scope, _json: Json) -> dict[str, str]:
    """Write the agent's missing Hidden and Core tests in the background."""
    db = scope.db
    project, plan = await _project(scope, project_id)
    if plan.get("template") == "task":
        raise HTTPException(status_code=409, detail=NOT_AVAILABLE)
    if not _available(plan) or await versions_store.current_version(db, project.id) is None:
        raise HTTPException(status_code=409, detail=pools.NO_PLAN)
    if not runs.reserve(project.id):
        raise HTTPException(status_code=409, detail=runs.BUSY)
    try:
        row = await ensure_row(db, project.id, project.owner_id)
        row.pools_status, row.pools_error = "generating", None
        await db.commit()
    except BaseException:
        runs.release(project.id)
        raise
    pools.start(request.app, project.id, project.owner_id)
    return {"poolsStatus": "generating"}


# ---- the setting and standing

NEEDED = {
    "cleanReleases": AUTOMATIC_CLEAN_RELEASES,
    "anchors": MIN_ANCHORS,
    "core": gate.READY_CORE,
    "hidden": gate.READY_HIDDEN,
}


class AutonomyBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["earned", "suggest", "off"]


async def _view(
    request: Request, scope: OwnerScope, project: Project, plan: dict[str, Any]
) -> dict[str, Any]:
    """The setting as Studio shows it; creates the row on first read and ends a generation no
    run here still owns. The caller commits."""
    db, settings = scope.db, request.app.state.settings
    row = await ensure_row(db, project.id, project.owner_id)
    if row.pools_status == "generating" and not runs.busy(project.id):
        row.pools_status, row.pools_error = "failed", pools.INTERRUPTED
    rows = await saved.list_rows(db, project.id)
    try:
        core = [
            {"id": r.id, "input": pools.input_line(saved.open_case(r, settings))}
            for r in rows
            if r.pool == "core"
        ]
    except ConnectionsError as e:
        raise HTTPException(status_code=409, detail=str(e)) from None
    anchors = len(await load_anchors(db, settings, project.id)) if _available(plan) else 0
    return {
        "mode": row.mode,
        "standing": row.standing,
        "cleanReleases": row.clean_releases,
        "needed": dict(NEEDED),
        "have": {
            "anchors": anchors,
            "core": len(core),
            "hidden": sum(1 for r in rows if r.pool == "hidden"),
        },
        "poolsStatus": row.pools_status,
        "poolsError": row.pools_error,
        "coreTests": core,
        "available": _available(plan),
    }


@router.get("/{project_id}/autonomy")
async def get_autonomy(project_id: str, request: Request, scope: Scope) -> dict[str, Any]:
    project, plan = await _project(scope, project_id)
    view = await _view(request, scope, project, plan)
    await scope.db.commit()
    return view


@router.put("/{project_id}/autonomy")
async def put_autonomy(
    project_id: str, body: AutonomyBody, request: Request, scope: Scope, _json: Json
) -> dict[str, Any]:
    """Set the mode. Choosing Earned or Suggest while the agent has never had its tests
    written starts writing them (when its run slot is free; otherwise the next trigger does).
    Standing is never set here."""
    db = scope.db
    project, plan = await _project(scope, project_id)
    if plan.get("template") == "task":
        raise HTTPException(status_code=409, detail=NOT_AVAILABLE)
    if not _available(plan):
        raise HTTPException(status_code=409, detail=pools.NO_PLAN)
    row = await ensure_row(db, project.id, project.owner_id)
    row.mode = body.mode
    start = (
        body.mode != "off"
        and row.pools_status == "none"
        and await versions_store.current_version(db, project.id) is not None
        and runs.reserve(project.id)
    )
    try:
        if start:
            row.pools_status, row.pools_error = "generating", None
        view = await _view(request, scope, project, plan)
        await db.commit()
    except BaseException:
        if start:
            runs.release(project.id)
        raise
    if start:
        pools.start(request.app, project.id, project.owner_id)
    return view
