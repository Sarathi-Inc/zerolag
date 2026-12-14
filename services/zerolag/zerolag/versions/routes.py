"""/api/projects/{id}/changes: an agent's versions and Changes list, and one-click revert.

Owner-scoped through `OwnerScope`: another person's project is a 404.
"""

import logging
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from zerolag.assistant.runtime import unseal
from zerolag.autonomy import history
from zerolag.builder.models import Project
from zerolag.builder.routes import Json
from zerolag.connections.crypto import ConnectionsError
from zerolag.employees.models import Employee
from zerolag.feedback import store as feedback_store
from zerolag.generate.build import build_running, busy_message
from zerolag.generate.models import Build
from zerolag.improve import store as improve_store
from zerolag.runtime import deploy, preview
from zerolag.runtime.models import AgentRuntime
from zerolag.runtime.target import RuntimeUnavailable
from zerolag.scoped import OwnerScope, owner_scope
from zerolag.versions import cases as saved
from zerolag.versions import rebuild_check, runs, store
from zerolag.versions.models import AgentVersion, CaseRun, SavedCase

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/projects", tags=["versions"])

Scope = Annotated[OwnerScope, Depends(owner_scope)]


def _iso(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


REVERTED_REASON = "The agent was reverted."
OLDER_PLAN = "That version used an older plan. Change the plan in the builder instead."


async def _write_back(app: Any, item_ids: list[str]) -> None:
    """Tell callers' agents the new statuses now (the sync does it otherwise)."""
    for item_id in item_ids:
        try:
            await feedback_store.write_back(app, item_id)
        except Exception:
            log.warning("couldn't write a feedback status back to an agent", exc_info=True)


class RevertBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(ge=1)


async def _changes(scope: OwnerScope, project: Project, settings: Any) -> dict[str, Any]:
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
    improvements = (
        await improve_store.approved_details(db, project.id)
        if any(v.kind == "improve" for v in versions)
        else {}
    )
    out_versions = []
    for v in versions:
        build = builds.get(v.build_id)
        cases = [c for c in (build.cases if build else None) or [] if isinstance(c, dict)]
        entry: dict[str, Any] = {
            "number": v.number,
            "kind": v.kind,
            "summary": v.summary,
            "createdAt": _iso(v.created_at),
            "planVersion": build.prd_version if build else v.prd_version,
            "casesPassed": sum(1 for c in cases if c.get("passed")),
            "casesTotal": len(cases),
        }
        # an owner's rebuild checked against the saved tests (a warning), or None
        entry["check"] = rebuild_check.check_json(v, settings)
        if v.kind == "improve":
            entry["improvement"] = improvements.get(v.number)
        out_versions.append(entry)
    return {
        "current": current.number if current else None,
        # an AI employee's learned rules on its current version (its Role shows them);
        # None for a built agent, whose rules live in its build
        "currentRules": current.rules if current else None,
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
async def get_changes(project_id: str, request: Request, scope: Scope) -> dict[str, Any]:
    return await _changes(scope, await scope.get(Project, project_id), request.app.state.settings)


@router.post("/{project_id}/changes/revert")
async def revert(
    project_id: str, body: RevertBody, request: Request, scope: Scope, _json: Json
) -> dict[str, Any]:
    """Make an earlier version the current one: pin it, redeploy it when the agent is
    deployed, and note it in the Changes list. An AI employee reverts only to a version on
    the plan version it runs (its learned rules); it is never deployed, and its jobs read the
    pinned rules."""
    app, db = request.app, scope.db
    project = await scope.get(Project, project_id)
    await db.refresh(project, with_for_update=True)  # a build starting now waits, then is seen
    if build_running(project.id) or project.status == "building":
        raise HTTPException(status_code=409, detail=busy_message(project.id))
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
    employee = version.build_id is None
    if employee:
        runs_on = await db.scalar(
            select(Employee.prd_version).where(Employee.project_id == project.id)
        )
        if version.prd_version != runs_on:
            raise HTTPException(status_code=409, detail=OLDER_PLAN)
    # Pinned, noted and the undone feedback moved in this locked transaction, before the
    # redeploy: a failed redeploy leaves this version current, as an approval does.
    moved = await improve_store.close_stale(db, project.id, REVERTED_REASON)
    moved += await improve_store.mark_reverted(db, project.id, body.version)
    project.current_version_id = version.id
    await store.record_change(
        db, project.id, project.owner_id, "revert", f"Reverted to v{body.version}.", body.version
    )
    if employee:  # its jobs read the pinned rules from now
        await history.record_live(db, project.id, project.owner_id, version.number, None, "owner")
    runtime = await db.scalar(select(AgentRuntime).where(AgentRuntime.project_id == project.id))
    deployed = runtime is not None and runtime.deployed_status == "running"
    build_id = version.build_id
    await db.commit()  # hold no lock or connection while the agent redeploys
    await _write_back(app, moved)
    if employee:
        project = await scope.get(Project, project_id)
        return await _changes(scope, project, app.state.settings)
    await preview.stop_preview(app, project.id)  # the next Test message starts on this build
    if deployed:
        try:
            await deploy._start_deploy(app, project.id, False, build_id=build_id)
        except deploy._NotReady:
            raise HTTPException(status_code=409, detail=deploy.NOT_READY_MESSAGE) from None
        except RuntimeUnavailable as e:
            raise HTTPException(status_code=503, detail=str(e)) from None
    project = await scope.get(Project, project_id)
    return await _changes(scope, project, app.state.settings)


class CaseBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    case: dict[str, Any]


def _plain(e: ConnectionsError) -> HTTPException:
    return HTTPException(status_code=409, detail=str(e))


def _case_json(row: SavedCase, settings: Any) -> dict[str, Any]:
    return {
        "id": row.id,
        "source": row.source,
        "pool": row.pool,
        "case": saved.open_case(row, settings),
        "createdAt": _iso(row.created_at),
        "updatedAt": _iso(row.updated_at),
    }


async def _saved_project(scope: OwnerScope, project_id: str) -> tuple[Project, dict[str, Any]]:
    """The owned project and its latest plan; 409 unless it is a chat or io agent or an AI
    employee."""
    project = await scope.get(Project, project_id)
    plan = await saved.plan_data(scope.db, project.id)
    if plan.get("template") not in saved.SAVED_TEMPLATES:
        raise HTTPException(status_code=409, detail=saved.WRONG_TEMPLATE)
    return project, plan


def _checked(body: CaseBody, plan: dict[str, Any]) -> dict[str, Any]:
    try:
        return saved.check_case(body.case, plan)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from None


@router.get("/{project_id}/cases")
async def list_cases(project_id: str, request: Request, scope: Scope) -> dict[str, Any]:
    project, _plan = await _saved_project(scope, project_id)
    settings = request.app.state.settings
    rows = await saved.list_rows(scope.db, project.id)
    try:
        return {"cases": [_case_json(r, settings) for r in rows]}
    except ConnectionsError as e:
        raise _plain(e) from None


@router.post("/{project_id}/cases", status_code=201)
async def add_case(
    project_id: str, body: CaseBody, request: Request, scope: Scope, _json: Json
) -> dict[str, Any]:
    db, settings = scope.db, request.app.state.settings
    project, plan = await _saved_project(scope, project_id)
    case = _checked(body, plan)
    try:
        row = await store.add_saved_case(
            db, settings, project, project.owner_id, "owner", case, "Added a saved test case."
        )
    except saved.CaseRefused as e:
        raise HTTPException(status_code=409, detail=str(e)) from None
    except ConnectionsError as e:
        raise _plain(e) from None
    await db.commit()
    await db.refresh(row)
    try:
        return _case_json(row, settings)
    except ConnectionsError as e:
        raise _plain(e) from None


async def _saved_case(scope: OwnerScope, project: Project, case_id: str) -> SavedCase:
    row = await scope.get(SavedCase, case_id)
    if row.project_id != project.id:
        raise HTTPException(status_code=404, detail="Not found")
    return row


@router.put("/{project_id}/cases/{case_id}")
async def edit_case(
    project_id: str, case_id: str, body: CaseBody, request: Request, scope: Scope, _json: Json
) -> dict[str, Any]:
    db, settings = scope.db, request.app.state.settings
    project, plan = await _saved_project(scope, project_id)
    row = await _saved_case(scope, project, case_id)
    case = _checked(body, plan)
    await db.refresh(project, with_for_update=True)
    digest = saved.case_hash(case)
    other = await saved.find_by_hash(db, project.id, digest)
    if other is not None and other.id != row.id:
        raise HTTPException(status_code=409, detail=saved.DUPLICATE)
    try:
        row.case_ciphertext = saved.seal_case(case, settings)
    except ConnectionsError as e:
        raise _plain(e) from None
    row.case_hash = digest
    await db.flush()
    await store.record_change(
        db, project.id, project.owner_id, "case_edited", "Edited a saved test case."
    )
    await db.commit()
    await db.refresh(row)
    try:
        return _case_json(row, settings)
    except ConnectionsError as e:
        raise _plain(e) from None


@router.delete("/{project_id}/cases/{case_id}", status_code=204)
async def remove_case(project_id: str, case_id: str, scope: Scope) -> Response:
    db = scope.db
    project, _plan = await _saved_project(scope, project_id)
    row = await _saved_case(scope, project, case_id)
    await db.delete(row)
    await store.record_change(
        db, project.id, project.owner_id, "case_removed", "Removed a saved test case."
    )
    await db.commit()
    return Response(status_code=204)


class RunBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(ge=1)


NOT_CURRENT = "An AI employee's saved tests run on its current version."


# Declared before `/cases/{case_id}` routes, which only take PUT and DELETE.
@router.post("/{project_id}/cases/runs", status_code=202)
async def start_run(
    project_id: str, body: RunBody, request: Request, scope: Scope, _json: Json
) -> dict[str, str]:
    """Run the saved set on a version in the background; poll the run for the results. An
    AI employee's run replays its cases on its current version, never a build."""
    app, db = request.app, scope.db
    project, plan = await _saved_project(scope, project_id)
    version = await db.scalar(
        select(AgentVersion).where(
            AgentVersion.project_id == project.id, AgentVersion.number == body.version
        )
    )
    employee = plan.get("template") == "employee"
    if version is None and employee and await store.current_version(db, project.id) is None:
        raise HTTPException(status_code=409, detail=runs.NO_VERSION)
    if version is None:
        raise HTTPException(status_code=404, detail=f"No version {body.version} for this agent.")
    build_id = version.build_id
    if employee:
        current = await store.current_version(db, project.id)
        if current is None or current.id != version.id:
            raise HTTPException(status_code=409, detail=NOT_CURRENT)
        build_id = None
    elif build_id is None:
        raise HTTPException(status_code=409, detail=saved.WRONG_TEMPLATE)
    if not runs.reserve(project.id):
        raise HTTPException(status_code=409, detail=runs.BUSY)
    try:
        await runs.fail_interrupted(db, project.id)  # rows no run here still owns
        run = CaseRun(
            project_id=project.id,
            owner_id=project.owner_id,
            version_number=body.version,
            status="running",
        )
        db.add(run)
        await db.commit()
    except BaseException:
        runs.release(project.id)
        raise
    runs.start(app, run.id, project.id, project.owner_id, build_id)
    return {"id": run.id}


async def _run_json(scope: OwnerScope, request: Request, run: CaseRun) -> dict[str, Any]:
    if runs.end_if_interrupted(run):  # cut off by a restart: no run here owns it
        await scope.db.commit()
    results: list[Any] = []
    error = run.error
    if run.results_json is not None:
        try:
            results = unseal(run.results_json, request.app.state.settings)
        except (ConnectionsError, ValueError):
            error = saved.UNREADABLE
    return {
        "id": run.id,
        "version": run.version_number,
        "status": run.status,
        "passed": run.passed,
        "total": run.total,
        "results": results,
        "error": error,
    }


@router.get("/{project_id}/cases/runs/latest")
async def get_latest_run(project_id: str, request: Request, scope: Scope) -> dict[str, Any]:
    project = await scope.get(Project, project_id)
    run = await scope.db.scalar(
        select(CaseRun)
        .where(CaseRun.project_id == project.id)
        .order_by(CaseRun.created_at.desc(), CaseRun.id.desc())
        .limit(1)
    )
    if run is None:
        raise HTTPException(status_code=404, detail="No test runs yet for this agent.")
    return await _run_json(scope, request, run)


@router.get("/{project_id}/cases/runs/{run_id}")
async def get_run(project_id: str, run_id: str, request: Request, scope: Scope) -> dict[str, Any]:
    project = await scope.get(Project, project_id)
    run = await scope.get(CaseRun, run_id)
    if run.project_id != project.id:
        raise HTTPException(status_code=404, detail="Not found")
    return await _run_json(scope, request, run)
