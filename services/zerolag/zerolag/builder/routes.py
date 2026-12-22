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
from zerolag.builder import turns
from zerolag.builder.change import change_view, has_ready_build, is_built_agent, waiting_change
from zerolag.builder.loop import (
    BusyError,
    TurnError,
    hide_names_in,
    names_pattern,
    run_turn,
    turn_running,
)
from zerolag.builder.models import PrdVersion, Project
from zerolag.builder.prd import Prd, PrdView, tier_for
from zerolag.builder.roster import helper_runs, own_runs, roster, week_start
from zerolag.builder.tools import (
    EMPLOYEE_OWNER_ADDS_ONLY,
    OWNER_MAKES_EMPLOYEES,
    collaborator_refusal,
    latest_version,
    owner_named_agents,
    unshared_names,
)
from zerolag.employees.identity import activate
from zerolag.employees.models import Employee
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
from zerolag.orgs.access import visible_ids
from zerolag.proxy.limits import for_collaborator, is_limit_refusal, json_for_collaborator
from zerolag.proxy.tokens import token_kw
from zerolag.runtime.models import AgentRuntime
from zerolag.scoped import OwnerScope, owner_scope
from zerolag.sharing.access import (
    Agent,
    AgentAccess,
    actor_id_of,
    actor_of,
    actor_user_id_of,
    not_owner,
    payer_id_of,
)
from zerolag.sharing.models import ProjectCollaborator
from zerolag.teams.build import (
    PART_OF_TEAM,
    TeamRefused,
    approve_team,
    built_through_team,
    end_dropped_team,
)
from zerolag.teams.drafts import team_lead_view, team_view
from zerolag.usage.summary import usage_summary
from zerolag.versions.store import current_version

router = APIRouter(prefix="/api/projects", tags=["projects"])

Scope = Annotated[OwnerScope, Depends(owner_scope)]
CurrentUser = Annotated[User, Depends(current_user)]
Days = Annotated[int, Query(ge=1, le=90)]
# CSRF guard, declared after `Scope` on each write route so login is checked first. On an
# `Agent` route: `_user: CurrentUser, _json: Json, access: Agent`, so login, then content
# type, then the project lookup (a non-JSON write is 415, not 404).
Json = Annotated[None, Depends(require_json)]
UserText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=8000)]

UNTITLED = "New agent"
# The usage summary's account-wide figures, hidden from a collaborator.
ACCOUNT_FIGURES = ("accountSpentUsd", "capUsd", "agentSpentUsd", "agentCapUsd")
APPROVED_MESSAGE = "This plan is already approved."
NO_TIER_MESSAGE = "That model size isn't available right now."
NO_PLAN_MESSAGE = "There's no plan to approve yet."
OWNER_PUTS_LIVE = "Only the owner can put a change to an AI employee live. They'll see it waiting."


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


def _hide_owner_limit(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The builder chat as a collaborator sees it: the owner's spending refusals (from the
    owner's own turns) never show the owner's amount or admin contact."""
    return [
        {**m, "text": for_collaborator(m.get("text"))}
        if m.get("role") == "assistant" and is_limit_refusal(m.get("text"))
        else m
        for m in messages
    ]


async def _messages_for(db: AsyncSession, project: Project) -> list[dict[str, Any]]:
    """The builder chat as a co-editor or collaborator reads it: never the owner's spending
    refusals, nor the names of the owner's other knowledge bases and apps (`unshared_names`,
    as their builder turns hide them from the model)."""
    pattern = names_pattern(await unshared_names(db, project))
    return [hide_names_in(m, pattern) for m in _hide_owner_limit(project.messages)]


async def _draft(
    db: AsyncSession, project: Project, settings: Any, collaborator: bool = False
) -> dict[str, Any]:
    """The project in the Studio's `Draft` shape; `collaborator`: as a co-editor or one of the
    agent's collaborators sees it (the owner's spending refusals hidden, and the owner's
    knowledge bases and apps the plan doesn't use read "[not shared]" in the chat)."""
    latest = await latest_version(db, project.id)
    await db.refresh(project)  # onupdate columns are expired by a flush
    build = await build_summary(db, project.id)
    change = await change_view(db, project, settings)
    if collaborator and build is not None:
        build["error"] = for_collaborator(build["error"])
        # each case's and check's text too (an owner's case refused for the owner's spending)
        build["cases"] = json_for_collaborator(build["cases"])
        build["checks"] = json_for_collaborator(build["checks"])
    if collaborator and change is not None:
        change["error"] = for_collaborator(change["error"])
    return {
        "id": project.id,
        "prompt": project.prompt,
        "title": project.title,
        "status": project.status,
        "messages": await _messages_for(db, project) if collaborator else project.messages,
        "prd": latest.data if latest else None,
        "knowledgeMissing": await _knowledge_missing(
            db, project.owner_id, latest.data if latest else None
        ),
        "createdAt": _iso(project.created_at),
        "updatedAt": _iso(project.updated_at),
        "build": build,
        "change": change,
        "hasReadyBuild": await has_ready_build(db, project.id),
        # Level 9 teams: a lead's members as the plan view shows them; a drafted member's lead
        "team": await team_view(
            db, project.owner_id, project.id, (latest.data if latest else {}).get("team")
        ),
        "teamLead": await team_lead_view(db, project),
    }


def _start_from(text: str):
    """An empty project starts from its first message: its prompt and title are set with
    the person's message, so they are committed together."""

    def start(project: Project) -> None:
        if not project.prompt and project.status == "conversing":
            project.prompt = text
            if project.title == UNTITLED:
                project.title = _title_of(text)

    return start


async def _turn(
    request: Request,
    scope: OwnerScope,
    project: Project,
    text: str,
    author_email: str | None = None,
    actor_user_id: str | None = None,
    payer_id: str | None = None,
) -> None:
    """`author_email`: a collaborator's or co-editor's turn (their email is kept on their
    message); `actor_user_id`: that collaborator (their turn counts toward the helper
    allowance); `payer_id`: that co-editor (their turn is spent on their own account).
    Refused while a personal token's turn of the project is queued or running."""
    if await turns.token_turn_open(scope.db, project.id):
        raise HTTPException(status_code=409, detail=turns.BUSY)
    try:
        await run_turn(
            request.app,
            scope.db,
            project,
            text,
            _start_from(text),
            collaborator=author_email is not None,
            author_email=author_email,
            actor_user_id=actor_user_id,
            payer_id=payer_id,
        )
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
    return await _rows(scope.db, user, projects)


@router.get("/shared")
async def list_shared(scope: Scope, user: CurrentUser) -> list[dict[str, Any]]:
    """The agents shared with the signed-in person (the same rows as `GET /api/projects`),
    each with its owner's email, `isEmployee` and `access`: "edit" (a co-editor),
    "collaborator" (an invite link) or "use" (shared with their organisation or a department,
    `orgs.access`); an edit share wins, then a collaborator row. A co-editor's or a
    collaborator's row has `needs_you` always false and `runs_week` counting only their own
    runs (a collaborator's tests); a "use" row holds only `id`, `title`, `status`, `ownerEmail`,
    `isEmployee`, `access`, the person's own finished jobs this week (`runs_week`) and, for a
    chat or io agent, `tryPage` (`preview.try_page`: its template and memory, or null). An
    agent whose owner is disabled is left out (`sharing.access`)."""
    db = scope.db
    collaborating = set(
        (
            await db.scalars(
                select(ProjectCollaborator.project_id).where(ProjectCollaborator.user_id == user.id)
            )
        ).all()
    )
    levels = await visible_ids(db, user, "agent")
    editing = {i for i, level in levels.items() if level == "edit"}
    collaborating -= editing
    used = set(levels) - collaborating - editing
    found = (
        await db.execute(
            select(Project, User.email)
            .join(User, User.id == Project.owner_id)
            .where(
                Project.id.in_(collaborating | used | editing),
                Project.owner_id != user.id,
                Project.kind == "agent",
                User.disabled_at.is_(None),
            )
            .order_by(Project.updated_at.desc())
        )
    ).all()
    owners = {p.id: email for p, email in found}
    rows: list[dict[str, Any]] = []
    for owner_id in dict.fromkeys(p.owner_id for p, _ in found):
        mine = [p for p, _ in found if p.owner_id == owner_id]
        rows += await _rows(db, user, mine, owner_id)
    order = {p.id: i for i, (p, _) in enumerate(found)}
    rows.sort(key=lambda r: order[r["id"]])
    employees = set(
        (
            await db.scalars(
                select(Employee.project_id).where(Employee.project_id.in_(list(owners)))
            )
        ).all()
    )
    # The owner's signals stay theirs: a collaborator sees only their own tests' runs, and a
    # person using it only their own jobs.
    since = week_start(user.timezone, datetime.now(UTC))
    helped = await helper_runs(db, user.id, [i for i in owners if i in collaborating], since)
    own = await own_runs(db, user.id, [i for i in owners if i in used | editing], since)
    out: list[dict[str, Any]] = []
    for r in rows:
        shared = {"ownerEmail": owners[r["id"]], "isEmployee": r["id"] in employees}
        if r["id"] in editing:
            out.append(
                {
                    **r,
                    "needs_you": False,
                    "runs_week": own.get(r["id"], 0),
                    **shared,
                    "access": "edit",
                }
            )
        elif r["id"] in collaborating:
            out.append(
                {
                    **r,
                    "needs_you": False,
                    "runs_week": helped.get(r["id"], 0),
                    **shared,
                    "access": "collaborator",
                }
            )
        else:
            # A person using it sees what it is and their own runs, none of the owner's
            # builder, plan, version, test or deployment figures; a chat or io agent also
            # what its Try page needs (`tryPage`, null when they can't try it yet).
            from zerolag.runtime.preview import try_page

            row = {
                **{k: r[k] for k in ("id", "title", "status")},
                "runs_week": own.get(r["id"], 0),
                **shared,
                "access": "use",
            }
            if not shared["isEmployee"]:
                project = next(p for p, _ in found if p.id == r["id"])
                row["tryPage"] = await try_page(db, project)
            out.append(row)
    return out


async def _rows(
    db: AsyncSession, user: User, projects: list[Project], owner_id: str | None = None
) -> list[dict[str, Any]]:
    """The Agents list's rows; `owner_id` is the projects' owner (the signed-in person's own
    by default)."""
    ids = [p.id for p in projects]
    deployed = await _deployments(db, ids)
    # The Agents list's numbers (job line, version, saved tests, this week, needs you).
    extra = await roster(db, owner_id or user.id, ids, week_start(user.timezone, datetime.now(UTC)))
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


async def agent_view(
    access: AgentAccess, settings: Any, project: Project | None = None
) -> dict[str, Any]:
    """The draft as the signed-in person sees it, with what they may do on it (`access`)."""
    out = await _draft(access.scope.db, project or access.project, settings, not_owner(access))
    out["access"] = {"role": access.role, "ownerEmail": access.owner.email}
    return out


@router.get("/{project_id}")
async def get_project(access: Agent, request: Request) -> dict[str, Any]:
    """The project, with what the signed-in person may do on it (`access`)."""
    return await agent_view(access, request.app.state.settings)


@router.get("/{project_id}/usage")
async def project_usage(access: Agent, request: Request, days: Days = 30) -> dict[str, Any]:
    # The owner's usage (a collaborator's turns are spent on the owner's account). Never a
    # co-editor's to read: it isn't there for them.
    if access.role == "editor":
        raise HTTPException(status_code=404, detail="Not found")
    out = await usage_summary(
        access.scope.db,
        access.owner,
        request.app.state.catalog,
        request.app.state.settings,
        days,
        access.project.id,
    )
    if access.role == "collaborator":  # this agent's figures only, never the account's
        out["today"].update(dict.fromkeys(ACCOUNT_FIGURES))
    return out


@router.get("/{project_id}/versions")
async def list_versions(access: Agent) -> list[dict[str, Any]]:
    db, project_id = access.scope.db, access.project.id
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
    _user: CurrentUser, _json: Json, access: Agent, request: Request, body: MessageBody
) -> dict[str, Any]:
    project = access.project
    # A co-editor's or a collaborator's turn: their email is kept on their message, and the
    # builder never shows them the owner's other things (`collaborator` semantics).
    author = access.user.email if not_owner(access) else None
    await _turn(
        request,
        access.scope,
        project,
        body.text,
        author,
        actor_user_id_of(access),
        payer_id_of(access),
    )
    return await agent_view(access, request.app.state.settings, project)


async def _collaborator_employee_refusal(db: Any, project: Project, latest: Any) -> str | None:
    """A collaborator approving an AI employee's plan: only a plan they could have made
    (`collaborator_refusal`) against the version the employee runs now; never one that
    turns a plain agent into an employee."""
    employee = await db.scalar(select(Employee).where(Employee.project_id == project.id))
    if employee is None:
        return OWNER_MAKES_EMPLOYEES
    active = await db.scalar(
        select(PrdVersion).where(
            PrdVersion.project_id == project.id, PrdVersion.version == employee.prd_version
        )
    )
    try:
        prd = PrdView.model_validate(latest.data)
    except ValueError:
        return EMPLOYEE_OWNER_ADDS_ONLY
    return collaborator_refusal(active.data if active else None, prd, True)


@router.post("/{project_id}/approve")
async def approve_project(
    _user: CurrentUser,
    _json: Json,
    access: Agent,
    request: Request,
    body: ApproveBody | None = None,
) -> dict[str, Any]:
    db = access.scope.db
    project = access.project
    # Lock the project row: a second approve waits here, then sees the new status.
    await db.refresh(project, with_for_update=True)
    if turn_running(project.id):  # a running turn could still submit a new version
        raise HTTPException(status_code=409, detail=BusyError.message)
    if build_running(project.id) or project.status == "building":
        raise HTTPException(status_code=409, detail=busy_message(project.id))
    latest = await latest_version(db, project.id)
    if project.team_lead_id is not None and not await built_through_team(db, project):
        # a drafted team member is approved with its team (Level 9)
        raise HTTPException(status_code=409, detail=PART_OF_TEAM)
    if await is_built_agent(db, project):
        waiting = await waiting_change(db, project.id)
        if waiting is None or latest is None or waiting.id != latest.id:
            raise HTTPException(status_code=409, detail=APPROVED_MESSAGE)
        # A change to a built agent builds beside the live version: the status stays.
        override = body.model_tier if body else None
        if override is not None and override != latest.data["modelTier"]["tier"]:
            latest = await _override_tier(request, db, project, latest, override)
        latest.approved_at = datetime.now(UTC)
        latest.payer_id = payer_id_of(access)
        try:
            await start_build(
                request.app,
                db,
                project,
                latest.version,
                actor=actor_of(access),
                actor_user_id=actor_user_id_of(access),
                actor_id=actor_id_of(access),
                payer_id=payer_id_of(access),
                keep_status=True,
                **token_kw(access.personal_token_id),
            )
        except BuildConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return await agent_view(access, request.app.state.settings, project)
    if (
        access.role == "collaborator"
        and latest is not None
        and latest.data.get("template") == EMPLOYEE
    ):  # helper mode: checked against the employee's active plan, as `submit_prd` does
        refusal = await _collaborator_employee_refusal(db, project, latest)
        if refusal is not None:
            raise HTTPException(status_code=403, detail=refusal)
        # Helper mode: a change they could make still waits for the owner to put it live
        # (it would drive the owner's routines and outside tasks), as the owner's Agents list
        # and Home show (`roster.waiting_for_owner`).
        raise HTTPException(
            status_code=409,
            detail=APPROVED_MESSAGE if latest.approved_at is not None else OWNER_PUTS_LIVE,
        )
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
    if latest.data.get("template") == EMPLOYEE and latest.data.get("team") is not None:
        # A team lead (Level 9): one approval builds its new members in order, then
        # activates the lead, in the background.
        await _retitle(db, project)
        try:
            editor = access.person if access.role == "editor" else None
            await approve_team(
                request.app,
                db,
                project,
                latest,
                **token_kw(access.personal_token_id),
                editor=editor,
                kept=await owner_named_agents(db, project.id) if editor else frozenset(),
            )
        except TeamRefused as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return await agent_view(access, request.app.state.settings, project)
    if latest.data.get("template") == EMPLOYEE:
        # An AI employee is activated, never built: no code, no container, no deploy.
        latest.approved_at = datetime.now(UTC)
        latest.payer_id = payer_id_of(access)
        await _retitle(db, project)
        before = await current_version(db, project.id)
        await end_dropped_team(db, project, latest)  # before activate moves the active plan
        await activate(
            db, project, latest.version, actor=actor_of(access), actor_id=actor_id_of(access)
        )
        after = await current_version(db, project.id)
        project.status = "ready"
        await db.commit()
        if before is not None and after is not None and after.id != before.id:
            # A new plan version made a new version: a waiting improvement is stale.
            await close_proposals(request.app, project.id)
        if after is not None and (before is None or after.id != before.id):
            # Level 8: its Hidden and Core tests are written in the background when it has none.
            from zerolag.autonomy import pools  # pools run agents, which import this module

            payer = payer_id_of(access)  # a co-editor's plan: its tests are on them
            pools.after_plan_version(
                request.app, project.id, project.owner_id, **({"payer_id": payer} if payer else {})
            )
        return await agent_view(access, request.app.state.settings, project)

    override = body.model_tier if body else None
    if override is not None and override != latest.data["modelTier"]["tier"]:
        latest = await _override_tier(request, db, project, latest, override)
    latest.approved_at = datetime.now(UTC)
    latest.payer_id = payer_id_of(access)
    await _retitle(db, project)
    try:  # sets `building`, commits, then runs the build in the background
        await start_build(
            request.app,
            db,
            project,
            latest.version,
            actor=actor_of(access),
            actor_user_id=actor_user_id_of(access),
            actor_id=actor_id_of(access),
            payer_id=payer_id_of(access),
            **token_kw(access.personal_token_id),
        )
    except BuildConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return await agent_view(access, request.app.state.settings, project)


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
