"""/api/projects: create a project, run builder turns, approve the plan.

Every route is owner-scoped through `OwnerScope`. A project is returned in the Studio app's
`Draft` shape (camelCase). The conversation transcript is server-side only.
"""

from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.accounts.deps import current_user
from zerolag.accounts.models import User
from zerolag.builder.change import change_view, has_ready_build, is_built_agent, waiting_change
from zerolag.builder.loop import BusyError, TurnError, run_turn, turn_running
from zerolag.builder.models import PrdVersion, Project
from zerolag.builder.prd import Prd, PrdView, tier_for
from zerolag.builder.roster import roster, week_start
from zerolag.builder.tools import latest_version
from zerolag.employees.identity import activate
from zerolag.employees.plan import EMPLOYEE
from zerolag.generate.build import (
    BuildConflict,
    build_running,
    build_summary,
    busy_message,
    close_proposals,
    start_build,
)
from zerolag.generate.models import Build
from zerolag.http import require_json
from zerolag.knowledge.plan import missing_names
from zerolag.models_catalog.catalog import NoModelForTier, TierDisabled
from zerolag.runtime.models import AgentRuntime
from zerolag.scoped import OwnerScope, owner_scope
from zerolag.usage.summary import usage_summary
from zerolag.versions.store import current_version

router = APIRouter(prefix="/api/projects", tags=["projects"])

Scope = Annotated[OwnerScope, Depends(owner_scope)]
CurrentUser = Annotated[User, Depends(current_user)]
Days = Annotated[int, Query(ge=1, le=90)]
# CSRF guard, declared after `Scope` on each write route so login is checked first.
Json = Annotated[None, Depends(require_json)]
UserText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=8000)]

UNTITLED = "New agent"
APPROVED_MESSAGE = "This plan is already approved."
NO_TIER_MESSAGE = "That model size isn't available right now."
NO_PLAN_MESSAGE = "There's no plan to approve yet."


class CreateBody(BaseModel):
    prompt: UserText | None = None


class MessageBody(BaseModel):
    text: UserText


class ApproveBody(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    model_tier: Literal["small", "standard"] | None = Field(default=None, alias="modelTier")


def _title_of(prompt: str) -> str:
    """Matches the app's `titleOf`."""
    return f"{prompt[:57]}..." if len(prompt) > 60 else prompt


def _iso(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat().replace("+00:00", "Z")


async def _retitle(db: AsyncSession, project: Project) -> None:
    if await has_ready_build(db, project.id):  # a built agent keeps its title
        return
    latest = await latest_version(db, project.id)
    if latest is not None:
        project.title = latest.data["name"]


async def _knowledge_missing(
    db: AsyncSession, owner_id: str, prd: dict[str, Any] | None
) -> list[str]:
    """The plan's company knowledge bases that match none of the owner's now (deleted or
    renamed since), for the plan view to mark. The stored plan is left as it is."""
    knowledge = (prd or {}).get("knowledge")
    if not isinstance(knowledge, dict):
        return []
    names = [n for n in knowledge.get("companyKnowledge") or [] if isinstance(n, str)]
    return await missing_names(db, owner_id, names)


async def _draft(db: AsyncSession, project: Project, settings: Any) -> dict[str, Any]:
    latest = await latest_version(db, project.id)
    await db.refresh(project)  # onupdate columns are expired by a flush
    return {
        "id": project.id,
        "prompt": project.prompt,
        "title": project.title,
        "status": project.status,
        "messages": project.messages,
        "prd": latest.data if latest else None,
        "knowledgeMissing": await _knowledge_missing(
            db, project.owner_id, latest.data if latest else None
        ),
        "createdAt": _iso(project.created_at),
        "updatedAt": _iso(project.updated_at),
        "build": await build_summary(db, project.id),
        "change": await change_view(db, project, settings),
        "hasReadyBuild": await has_ready_build(db, project.id),
    }


draft = _draft  # for the build routes


def _start_from(text: str):
    """An empty project starts from its first message: its prompt and title are set with
    the person's message, so they are committed together."""

    def start(project: Project) -> None:
        if not project.prompt and project.status == "conversing":
            project.prompt = text
            if project.title == UNTITLED:
                project.title = _title_of(text)

    return start


async def _turn(request: Request, scope: OwnerScope, project: Project, text: str) -> None:
    try:
        await run_turn(request.app, scope.db, project, text, _start_from(text))
    except TurnError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    await _retitle(scope.db, project)


@router.post("", status_code=201)
async def create_project(
    request: Request, scope: Scope, _json: Json, body: CreateBody
) -> dict[str, Any]:
    prompt = body.prompt or ""
    project = scope.add(
        Project(title=_title_of(prompt) or UNTITLED, prompt=prompt, status="conversing")
    )
    await scope.db.commit()  # run_turn works on a committed project
    if prompt:
        await _turn(request, scope, project, prompt)
    return await _draft(scope.db, project, request.app.state.settings)


@router.get("")
async def list_projects(scope: Scope, user: CurrentUser) -> list[dict[str, Any]]:
    projects = await scope.list(Project, order_by=Project.updated_at.desc())
    ids = [p.id for p in projects]
    deployed = await _deployments(scope.db, ids)
    # The Agents list's numbers (job line, version, saved tests, this week, needs you).
    extra = await roster(
        scope.db, scope.owner_id, ids, week_start(user.timezone, datetime.now(UTC))
    )
    return [
        {
            "id": p.id,
            "title": p.title,
            "status": p.status,
            "updatedAt": _iso(p.updated_at),
            "messageCount": len(p.messages or []),
            "deployment": deployed.get(p.id, "none"),
            **extra.get(p.id, {}),
        }
        for p in projects
    ]


async def _deployments(db: AsyncSession, project_ids: list[str]) -> dict[str, str]:
    """Each project's deploy status (none, deploying, running, stopped, failed)."""
    if not project_ids:
        return {}
    rows = await db.execute(
        select(AgentRuntime.project_id, AgentRuntime.deployed_status).where(
            AgentRuntime.project_id.in_(project_ids)
        )
    )
    return {project_id: status for project_id, status in rows}


@router.get("/{project_id}")
async def get_project(project_id: str, request: Request, scope: Scope) -> dict[str, Any]:
    return await _draft(scope.db, await scope.get(Project, project_id), request.app.state.settings)


@router.get("/{project_id}/usage")
async def project_usage(
    project_id: str, request: Request, scope: Scope, user: CurrentUser, days: Days = 30
) -> dict[str, Any]:
    await scope.get(Project, project_id)
    return await usage_summary(
        scope.db, user, request.app.state.catalog, request.app.state.settings, days, project_id
    )


@router.get("/{project_id}/versions")
async def list_versions(project_id: str, scope: Scope) -> list[dict[str, Any]]:
    await scope.get(Project, project_id)
    db = scope.db
    versions = (
        await db.scalars(
            select(PrdVersion)
            .where(PrdVersion.project_id == project_id)
            .order_by(PrdVersion.version.desc())
        )
    ).all()
    # The newest build of each plan version: one row per version, only the columns used.
    builds = {
        row.prd_version: row
        for row in await db.execute(
            select(Build.prd_version, Build.status, Build.finished_at, Build.cases)
            .where(Build.project_id == project_id, Build.candidate.is_(False))
            .distinct(Build.prd_version)
            .order_by(Build.prd_version, Build.created_at.desc())
        )
    }
    out: list[dict[str, Any]] = []
    for v in versions:
        b = builds.get(v.version)
        out.append(
            {
                "version": v.version,
                "createdAt": _iso(v.created_at),
                "approvedAt": _iso(v.approved_at) if v.approved_at else None,
                "changed": v.data.get("changed", []),
                "build": None
                if b is None
                else {
                    "status": b.status,
                    "finishedAt": _iso(b.finished_at) if b.finished_at else None,
                    # document checks waiting for documents ran nowhere: not counted
                    "casesPassed": sum(
                        1 for c in b.cases if c.get("passed") and not c.get("needs_documents")
                    ),
                    "casesTotal": sum(1 for c in b.cases if not c.get("needs_documents")),
                },
            }
        )
    return out


@router.post("/{project_id}/messages")
async def send_message(
    project_id: str, request: Request, scope: Scope, _json: Json, body: MessageBody
) -> dict[str, Any]:
    project = await scope.get(Project, project_id)
    await _turn(request, scope, project, body.text)
    return await _draft(scope.db, project, request.app.state.settings)


@router.post("/{project_id}/approve")
async def approve_project(
    project_id: str,
    request: Request,
    scope: Scope,
    _json: Json,
    body: ApproveBody | None = None,
) -> dict[str, Any]:
    db = scope.db
    project = await scope.get(Project, project_id)
    # Lock the project row: a second approve waits here, then sees the new status.
    await db.refresh(project, with_for_update=True)
    if turn_running(project.id):  # a running turn could still submit a new version
        raise HTTPException(status_code=409, detail=BusyError.message)
    if build_running(project.id) or project.status == "building":
        raise HTTPException(status_code=409, detail=busy_message(project.id))
    latest = await latest_version(db, project.id)
    if await is_built_agent(db, project):
        waiting = await waiting_change(db, project.id)
        if waiting is None or latest is None or waiting.id != latest.id:
            raise HTTPException(status_code=409, detail=APPROVED_MESSAGE)
        # A change to a built agent builds beside the live version: the status stays.
        override = body.model_tier if body else None
        if override is not None and override != latest.data["modelTier"]["tier"]:
            latest = await _override_tier(request, db, project, latest, override)
        latest.approved_at = datetime.now(UTC)
        try:
            await start_build(request.app, db, project, latest.version, keep_status=True)
        except BuildConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return await _draft(db, project, request.app.state.settings)
    if (
        project.status == "ready"
        and latest is not None
        and latest.approved_at is None
        and latest.data.get("template") == EMPLOYEE
    ):  # an active employee's new plan version: approving it re-activates the employee
        project.status = "prd"
    if project.status in ("approved", "ready", "build_failed"):
        raise HTTPException(status_code=409, detail=APPROVED_MESSAGE)
    if project.status != "prd" or latest is None:
        raise HTTPException(status_code=409, detail=NO_PLAN_MESSAGE)
    if latest.data.get("template") == EMPLOYEE:
        # An AI employee is activated, never built: no code, no container, no deploy.
        latest.approved_at = datetime.now(UTC)
        await _retitle(db, project)
        before = await current_version(db, project.id)
        await activate(db, project, latest.version)
        after = await current_version(db, project.id)
        project.status = "ready"
        await db.commit()
        if before is not None and after is not None and after.id != before.id:
            # A new plan version made a new version: a waiting improvement is stale.
            await close_proposals(request.app, project.id)
        if after is not None and (before is None or after.id != before.id):
            # Level 8: its Hidden and Core tests are written in the background when it has none.
            from zerolag.autonomy import pools  # pools run agents, which import this module

            pools.after_plan_version(request.app, project.id, project.owner_id)
        return await _draft(db, project, request.app.state.settings)

    override = body.model_tier if body else None
    if override is not None and override != latest.data["modelTier"]["tier"]:
        latest = await _override_tier(request, db, project, latest, override)
    latest.approved_at = datetime.now(UTC)
    await _retitle(db, project)
    try:  # sets `building`, commits, then runs the build in the background
        await start_build(request.app, db, project, latest.version)
    except BuildConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return await _draft(db, project, request.app.state.settings)


async def _override_tier(
    request: Request,
    db: AsyncSession,
    project: Project,
    latest: PrdVersion,
    tier: Literal["small", "standard"],
) -> PrdVersion:
    view = PrdView.model_validate(latest.data)
    prd = Prd.model_validate(view.model_dump(by_alias=True, include=set(Prd.model_fields)))
    app = request.app
    try:
        model_tier = tier_for(prd, app.state.catalog, app.state.provider_keys, override=tier)
    except (NoModelForTier, TierDisabled) as exc:
        raise HTTPException(status_code=409, detail=NO_TIER_MESSAGE) from exc
    new = view.model_copy(
        update={
            "model_tier": model_tier,
            "version": view.version + 1,
            "changed": ["modelTier"],
        }
    )
    row = PrdVersion(
        project_id=project.id,
        owner_id=project.owner_id,
        version=new.version,
        data=new.model_dump(by_alias=True, mode="json"),
    )
    db.add(row)
    await db.flush()
    return row
