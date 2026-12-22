"""/api/projects/{id}/changes: an agent's versions and Changes list, and one-click revert.

Open to the agent's collaborators (acting as the owner, `sharing.access`) except revert,
which is the owner's; a stranger's request is a 404.
"""

import logging
from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from zerolag.accounts.models import User
from zerolag.assistant.runtime import unseal
from zerolag.builder.models import Project
from zerolag.builder.routes import CurrentUser, Json
from zerolag.connections.crypto import ConnectionsError
from zerolag.feedback import store as feedback_store
from zerolag.generate.models import Build
from zerolag.improve import store as improve_store
from zerolag.proxy.limits import for_collaborator, json_for_collaborator
from zerolag.proxy.tokens import token_kw
from zerolag.runtime.models import AgentRuntime
from zerolag.scoped import OwnerScope
from zerolag.sharing.access import (
    NOT_OWNER,
    Agent,
    AgentAccess,
    OwnerAgent,
    actor_id_of,
    actor_of,
    employee_helper,
    not_owner,
    payer_id_of,
)
from zerolag.versions import cases as saved
from zerolag.versions import rebuild_check, runs, store
from zerolag.versions import revert as reverting
from zerolag.versions.models import AgentVersion, CaseRun, SavedCase

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/projects", tags=["versions"])


def _iso(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


REVERTED_REASON = reverting.REVERTED_REASON
OLDER_PLAN = reverting.OLDER_PLAN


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


async def _changes(
    scope: OwnerScope, project: Project, settings: Any, *, names: bool = True
) -> dict[str, Any]:
    """`names`: the Changes lines name the co-editor or collaborator who made each (their
    email), for the owner and co-editors; an outside collaborator reads no one's email."""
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
    changes = await store.list_changes(db, project.id)
    people = [c.actor_id for c in changes if c.actor_id is not None] if names else []
    emails = (
        dict((await db.execute(select(User.id, User.email).where(User.id.in_(people)))).all())
        if people
        else {}
    )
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
                # "agent" for a change it made by itself (a rollback), with its reason
                "actor": c.actor,
                # a co-editor's or collaborator's email (None for the owner, a token, the agent)
                "actorEmail": emails.get(c.actor_id) if c.actor_id else None,
                "reason": c.reason,
            }
            for c in changes
        ],
    }


@router.get("/{project_id}/changes")
async def get_changes(access: Agent, request: Request) -> dict[str, Any]:
    # an outside collaborator is outside the owner's organisation: no colleague's email
    return await _changes(
        access.scope,
        access.project,
        request.app.state.settings,
        names=access.role != "collaborator",
    )


@router.post("/{project_id}/changes/revert")
async def revert(
    _user: CurrentUser, _json: Json, access: OwnerAgent, body: RevertBody, request: Request
) -> dict[str, Any]:
    """Make an earlier version the current one: pin it, redeploy it when the agent is
    deployed, and note it in the Changes list. An AI employee reverts only to a version on
    the plan version it runs (its learned rules); it is never deployed, and its jobs read the
    pinned rules."""
    app, scope, project_id = request.app, access.scope, access.project.id
    project = access.project
    await scope.db.commit()  # revert_to locks the project in its own transaction
    try:
        await reverting.revert_to(app, project.id, body.version, "owner", None)
    except reverting.Refused as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from None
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


async def _saved_project(access: AgentAccess) -> tuple[Project, dict[str, Any]]:
    """The agent and its latest plan; 409 unless it is a chat or io agent or an AI
    employee."""
    scope, project = access.scope, access.project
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
async def list_cases(access: Agent, request: Request) -> dict[str, Any]:
    scope = access.scope
    project, _plan = await _saved_project(access)
    settings = request.app.state.settings
    rows = await saved.list_rows(scope.db, project.id)
    try:
        if not await employee_helper(access):
            return {"cases": [_case_json(r, settings) for r in rows]}
        # Helper mode: the owner's cases may hold their conversations' data; only the
        # collaborators' own are shown, and how many others there are.
        shown = [r for r in rows if r.source == "collaborator"]
        return {
            "cases": [_case_json(r, settings) for r in shown],
            "hiddenCount": len(rows) - len(shown),
        }
    except ConnectionsError as e:
        raise _plain(e) from None


@router.post("/{project_id}/cases", status_code=201)
async def add_case(
    _user: CurrentUser, _json: Json, access: Agent, body: CaseBody, request: Request
) -> dict[str, Any]:
    db, settings = access.scope.db, request.app.state.settings
    project, plan = await _saved_project(access)
    case = _checked(body, plan)
    try:
        who = actor_of(access)  # a collaborator's case is theirs (`autonomy.decide` asks)
        row = await store.add_saved_case(
            db,
            settings,
            project,
            project.owner_id,
            who,
            case,
            "Added a saved test case.",
            None,
            who,
            actor_id_of(access),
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


async def _saved_case(access: AgentAccess, project: Project, case_id: str) -> SavedCase:
    row = await access.scope.get(SavedCase, case_id)
    if row.project_id != project.id:
        raise HTTPException(status_code=404, detail="Not found")
    if row.source != "collaborator" and await employee_helper(access):
        raise HTTPException(status_code=404, detail="Not found")  # helper mode: not theirs
    return row


@router.put("/{project_id}/cases/{case_id}")
async def edit_case(
    case_id: str,
    _user: CurrentUser,
    _json: Json,
    access: Agent,
    body: CaseBody,
    request: Request,
) -> dict[str, Any]:
    scope = access.scope
    db, settings = scope.db, request.app.state.settings
    project, plan = await _saved_project(access)
    row = await _saved_case(access, project, case_id)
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
    # A collaborator's (or a personal token's) edit makes the case theirs; the owner's own
    # edit of such a case makes it the owner's.
    who = actor_of(access)
    if who in NOT_OWNER:
        row.source = who
    elif row.source in NOT_OWNER:
        row.source = who  # the owner's or a co-editor's: trusted again
    await db.flush()
    await store.record_change(
        db,
        project.id,
        project.owner_id,
        "case_edited",
        "Edited a saved test case.",
        actor=who,
        actor_id=actor_id_of(access),
    )
    await db.commit()
    await db.refresh(row)
    try:
        return _case_json(row, settings)
    except ConnectionsError as e:
        raise _plain(e) from None


@router.delete("/{project_id}/cases/{case_id}", status_code=204)
async def remove_case(case_id: str, access: Agent) -> Response:
    scope = access.scope
    db = scope.db
    project, _plan = await _saved_project(access)
    row = await _saved_case(access, project, case_id)
    await db.delete(row)
    await store.record_change(
        db,
        project.id,
        project.owner_id,
        "case_removed",
        "Removed a saved test case.",
        actor=actor_of(access),
        actor_id=actor_id_of(access),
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
    _user: CurrentUser, _json: Json, access: Agent, body: RunBody, request: Request
) -> dict[str, str]:
    """Run the saved set on a version in the background; poll the run for the results. An
    AI employee's run replays its cases on its current version, never a build."""
    app, db = request.app, access.scope.db
    project, plan = await _saved_project(access)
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
        raise HTTPException(status_code=409, detail=await runs.busy_detail(db, project.id))
    try:
        await runs.fail_interrupted(db, project.id)  # rows no run here still owns
        run = CaseRun(
            project_id=project.id,
            owner_id=project.owner_id,
            version_number=body.version,
            status="running",
            runtime_version=await runs.runtime_of(db, build_id),
        )
        db.add(run)
        await db.commit()
    except BaseException:
        runs.release(project.id)
        raise
    actor = access.user.id if access.role == "collaborator" else None  # counts as theirs
    runs.start(
        app,
        run.id,
        project.id,
        project.owner_id,
        build_id,
        actor,
        **token_kw(access.personal_token_id),
        payer_id=payer_id_of(access),
    )
    return {"id": run.id}


async def _run_json(
    scope: OwnerScope,
    request: Request,
    run: CaseRun,
    collaborator: bool = False,
    helper: bool = False,
) -> dict[str, Any]:
    """`helper`: shown to a collaborator on an AI employee, who sees only pass or fail for
    the cases they can't see (the owner's)."""
    if runs.end_if_interrupted(run):  # cut off by a restart: no run here owns it
        await scope.db.commit()
    results: list[Any] = []
    error = run.error
    if run.results_json is not None:
        try:
            results = unseal(run.results_json, request.app.state.settings)
        except (ConnectionsError, ValueError):
            error = saved.UNREADABLE
    if helper and isinstance(results, list):
        results = saved.hide_results(
            results, await saved.collaborator_case_ids(scope.db, run.project_id)
        )
    if collaborator:
        results = json_for_collaborator(results)
    return {
        "id": run.id,
        "version": run.version_number,
        "status": run.status,
        "passed": run.passed,
        "total": run.total,
        "results": results,
        # the owner's spending refusal stays theirs
        "error": for_collaborator(error) if collaborator else error,
    }


@router.get("/{project_id}/cases/runs/latest")
async def get_latest_run(access: Agent, request: Request) -> dict[str, Any]:
    scope, project = access.scope, access.project
    run = await scope.db.scalar(
        select(CaseRun)
        .where(CaseRun.project_id == project.id)
        .order_by(CaseRun.created_at.desc(), CaseRun.id.desc())
        .limit(1)
    )
    if run is None:
        raise HTTPException(status_code=404, detail="No test runs yet for this agent.")
    return await _run_json(scope, request, run, not_owner(access), await employee_helper(access))


@router.get("/{project_id}/cases/runs/{run_id}")
async def get_run(run_id: str, access: Agent, request: Request) -> dict[str, Any]:
    scope, project = access.scope, access.project
    run = await scope.get(CaseRun, run_id)
    if run.project_id != project.id:
        raise HTTPException(status_code=404, detail="Not found")
    return await _run_json(scope, request, run, not_owner(access), await employee_helper(access))
