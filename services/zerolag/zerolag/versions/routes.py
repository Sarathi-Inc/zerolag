"""/api/projects/{id}/changes: an agent's versions and Changes list, and one-click revert.

Owner-scoped through `OwnerScope`: another person's project is a 404.
"""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from zerolag.builder.models import Project
from zerolag.builder.routes import Json
from zerolag.generate.build import BUILDING_MESSAGE, build_running
from zerolag.generate.models import Build
from zerolag.runtime import deploy, preview
from zerolag.runtime.models import AgentRuntime
from zerolag.runtime.target import RuntimeUnavailable
from zerolag.scoped import OwnerScope, owner_scope
from zerolag.versions import store
from zerolag.versions.models import AgentVersion

router = APIRouter(prefix="/api/projects", tags=["versions"])

Scope = Annotated[OwnerScope, Depends(owner_scope)]


def _iso(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


class RevertBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(ge=1)


async def _changes(scope: OwnerScope, project: Project) -> dict[str, Any]:
    db = scope.db
    versions = list(
        await db.scalars(
            select(AgentVersion)
            .where(AgentVersion.project_id == project.id)
            .order_by(AgentVersion.number.desc())
        )
    )
    builds = {
        b.id: b
        for b in await db.scalars(select(Build).where(Build.id.in_([v.build_id for v in versions])))
    }
    current = await store.current_version(db, project.id)
    runtime = await db.scalar(select(AgentRuntime).where(AgentRuntime.project_id == project.id))
    live = None
    if runtime is not None and runtime.deployed_status == "running":
        live = next((v.number for v in versions if v.build_id == runtime.deployed_build_id), None)
    out_versions = []
    for v in versions:
        build = builds.get(v.build_id)
        cases = [c for c in (build.cases if build else None) or [] if isinstance(c, dict)]
        out_versions.append(
            {
                "number": v.number,
                "kind": v.kind,
                "summary": v.summary,
                "createdAt": _iso(v.created_at),
                "planVersion": build.prd_version if build else None,
                "casesPassed": sum(1 for c in cases if c.get("passed")),
                "casesTotal": len(cases),
            }
        )
    return {
        "current": current.number if current else None,
        "live": live,
        "versions": out_versions,
        "changes": [
            {
                "id": c.id,
                "kind": c.kind,
                "summary": c.summary,
                "versionNumber": c.version_number,
                "createdAt": _iso(c.created_at),
            }
            for c in await store.list_changes(db, project.id)
        ],
    }


@router.get("/{project_id}/changes")
async def get_changes(project_id: str, scope: Scope) -> dict[str, Any]:
    return await _changes(scope, await scope.get(Project, project_id))


@router.post("/{project_id}/changes/revert")
async def revert(
    project_id: str, body: RevertBody, request: Request, scope: Scope, _json: Json
) -> dict[str, Any]:
    """Make an earlier version the current one: pin it, redeploy it when the agent is
    deployed, and note it in the Changes list."""
    app, db = request.app, scope.db
    project = await scope.get(Project, project_id)
    await db.refresh(project, with_for_update=True)  # a build starting now waits, then is seen
    if build_running(project.id) or project.status == "building":
        raise HTTPException(status_code=409, detail=BUILDING_MESSAGE)
    if project.id in app.state.deploys:
        raise HTTPException(status_code=409, detail=deploy.BUSY_MESSAGE)
    version = await db.scalar(
        select(AgentVersion).where(
            AgentVersion.project_id == project.id, AgentVersion.number == body.version
        )
    )
    if version is None:
        raise HTTPException(status_code=404, detail=f"No version {body.version} for this agent.")
    current = await store.current_version(db, project.id)
    if current is not None and current.id == version.id:
        raise HTTPException(
            status_code=409, detail=f"v{body.version} is already the current version."
        )
    runtime = await db.scalar(select(AgentRuntime).where(AgentRuntime.project_id == project.id))
    deployed = runtime is not None and runtime.deployed_status == "running"
    owner_id, build_id = project.owner_id, version.build_id
    await db.commit()  # hold no lock or connection while the agent redeploys
    if deployed:
        try:
            await deploy._start_deploy(app, project.id, False, build_id=build_id)
        except deploy._NotReady:
            raise HTTPException(status_code=409, detail=deploy.NOT_READY_MESSAGE) from None
        except RuntimeUnavailable as e:
            raise HTTPException(status_code=503, detail=str(e)) from None
    project = await scope.get(Project, project_id)
    project.current_version_id = version.id
    await store.record_change(
        db, project.id, owner_id, "revert", f"Reverted to v{body.version}.", body.version
    )
    await db.commit()
    await preview.stop_preview(app, project.id)  # the next Test message starts on this build
    return await _changes(scope, project)
