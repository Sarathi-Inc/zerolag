"""/api/projects/{id}/autonomy: an agent's self-improvement setting, its standing, and its
Hidden and Core tests.

Owner-scoped through `OwnerScope`: another person's project is a 404. Every write is committed
before the response is sent.
"""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request

from zerolag.autonomy import pools
from zerolag.autonomy.store import ensure_row
from zerolag.builder.models import Project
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
async def prepare(project_id: str, request: Request, scope: Scope) -> dict[str, str]:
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
