"""/api/projects/{id}/team-build and /team-build/retry: a lead's latest team build, and Try
again. Owner only (a collaborator gets 403, anyone else 404). Writes are committed before the
response is sent."""

from typing import Any

from fastapi import APIRouter, HTTPException, Request

from zerolag.builder.routes import CurrentUser, Json
from zerolag.sharing.access import OwnerAgent, payer_id_of
from zerolag.teams.build import TeamRefused, latest_team_build, retry_team, view

NO_TEAM_BUILD = "This agent has no team build."

router = APIRouter(prefix="/api/projects", tags=["teams"])


@router.get("/{project_id}/team-build")
async def get_team_build(access: OwnerAgent) -> dict[str, Any]:
    row = await latest_team_build(access.scope.db, access.project.id)
    if row is None:
        raise HTTPException(status_code=404, detail=NO_TEAM_BUILD)
    return view(row)


@router.post("/{project_id}/team-build/retry")
async def retry_team_build(
    _user: CurrentUser, _json: Json, access: OwnerAgent, request: Request
) -> dict[str, Any]:
    db, lead = access.scope.db, access.project
    await db.refresh(lead, with_for_update=True)  # a second retry waits, then sees `building`
    try:
        row = await retry_team(request.app, db, lead, payer_id=payer_id_of(access))
    except TeamRefused as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return view(row)
