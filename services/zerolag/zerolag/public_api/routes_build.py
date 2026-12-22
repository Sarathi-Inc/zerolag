"""`/v1` calls that build: start an agent from a message, send the builder a message, read a
turn back, and approve the plan. The builder runs in the background (`builder.turns`); the
caller polls `get_turn`. Needs `build`. A token reaches the agents it starts.

Approving a plan runs the Studio's approval as the token's person: the owner, or a co-editor on
an agent shared with them. With the token's `confirm_risky` on, an AI employee's plan (it goes
live at once) and a plan adding risky actions (`risk.risky_additions`) become confirmation
requests that person answers in Zerolag (a co-editor's access is decided again then)."""

from datetime import UTC, datetime
from typing import Any

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.accounts.models import User
from zerolag.builder import turns
from zerolag.builder.change import latest_approved
from zerolag.builder.models import BuilderTurn, PrdVersion, Project
from zerolag.builder.routes import UNTITLED, ApproveBody, _title_of, approve_project
from zerolag.builder.tools import is_employee, latest_version
from zerolag.employees.plan import EMPLOYEE
from zerolag.generate.build import build_running, busy_message
from zerolag.outside import tokens
from zerolag.outside.keys import OutsideRefused
from zerolag.outside.routes import _headers
from zerolag.proxy.limits import spend_refusal
from zerolag.proxy.tokens import ModelToken, acting_for
from zerolag.public_api import requests
from zerolag.public_api.core import (
    STATE_PROJECT,
    Ctx,
    Requested,
    agent,
    call,
    person_access,
    request_for,
)
from zerolag.public_api.risk import risky_additions
from zerolag.sharing.access import AgentAccess
from zerolag.teams.build import PART_OF_TEAM, built_through_team
from zerolag.teams.drafts import drafts_of

BAD_MESSAGE = "The message must be text of 1 to 8,000 characters."
TURN_NOT_FOUND = "That turn wasn't found."
BAD_TIER = "The model tier must be small or standard."
APPROVE_PLAN = "approve_plan"
TIERS = ("small", "standard")
MAX_MESSAGE = 8_000


async def _message(request: Request) -> str:
    """The body's `message`: text of 1 to 8,000 characters."""
    try:
        body = await request.json()
    except ValueError:
        raise OutsideRefused(422, BAD_MESSAGE) from None
    text = body.get("message") if isinstance(body, dict) else None
    return _valid(text)


def _valid(text: Any) -> str:
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_MESSAGE:
        raise OutsideRefused(422, BAD_MESSAGE)
    return text


def _accepted(body: dict[str, Any]) -> JSONResponse:
    return JSONResponse(jsonable_encoder(body), status_code=202, headers=_headers())


def _idempotency(request: Request) -> str | None:
    key = request.headers.get("idempotency-key", "").strip()
    return key[:200] or None


START_AGENT_BODY = {
    "message": "text, 1 to 8,000 characters: what the agent should do",
}


@call("POST", "/v1/agents", "start_agent", "build", body=START_AGENT_BODY)
async def start_agent(ctx: Ctx) -> Any:
    """Start a new agent from a description; the builder answers in the background."""
    message = await _message(ctx.request)
    return _accepted(await start_agent_view(ctx, message, _idempotency(ctx.request)))


async def start_agent_view(ctx: Ctx, message: str, idem: str | None = None) -> dict[str, Any]:
    message = _valid(message)
    if idem is not None:  # a retry gets its agent and turn back, and starts nothing
        earlier = await turns.by_key_within_window(ctx.db, ctx.token.id, idem)
        if earlier is not None:
            return await _started(ctx, earlier)
    await _refuse_spent(ctx)
    # The Studio's `create_project`: the message is the prompt, and its start the title.
    project = Project(
        owner_id=ctx.owner.id,
        title=_title_of(message) or UNTITLED,
        prompt=message,
        status="conversing",
    )
    ctx.db.add(project)
    await ctx.db.flush()
    await tokens.add_agent(ctx.db, ctx.token.id, project.id)
    # Two starts of one key at once: the loser's commit fails on the unique key, rolling back
    # its project too, and `start` hands back the winner's turn.
    turn = await turns.start(ctx.request.app, ctx.db, project, message, ctx.token, idem)
    if turn.project_id != project.id:  # the other one won while this waited: drop this project
        await ctx.db.rollback()
        await ctx.db.refresh(turn)
    return await _started(ctx, turn)


async def _refuse_spent(ctx: Ctx) -> None:
    """No new agent while the builder couldn't spend: the owner's limits or the token's own
    daily cap reached (429, the gateway's sentence)."""
    # Not stored: its purpose, owner and personal token decide which limits apply.
    probe = ModelToken(owner_id=ctx.owner.id, purpose="builder", personal_token_id=ctx.token.id)
    settings = ctx.request.app.state.settings
    refusal = await spend_refusal(ctx.db, probe, ctx.owner, settings, datetime.now(UTC))
    if refusal is not None:
        raise OutsideRefused(429, refusal.sentence)


async def _started(ctx: Ctx, turn: BuilderTurn) -> dict[str, Any]:
    setattr(ctx.request.state, STATE_PROJECT, turn.project_id)
    return {"agent": {"id": turn.project_id}, "turn": await turns.view(ctx.db, turn)}


SEND_BUILDER_MESSAGE_BODY = {
    "message": "text, 1 to 8,000 characters: your message to the builder",
}


@call(
    "POST",
    "/v1/agents/{project_id}/messages",
    "send_builder_message",
    "build",
    body=SEND_BUILDER_MESSAGE_BODY,
)
async def send_builder_message(ctx: Ctx, project_id: str) -> Any:
    """Send the agent's builder a message; it answers in the background."""
    message = await _message(ctx.request)
    return _accepted(
        await send_builder_message_view(ctx, project_id, message, _idempotency(ctx.request))
    )


async def send_builder_message_view(
    ctx: Ctx, project_id: str, message: str, idem: str | None = None
) -> dict[str, Any]:
    message = _valid(message)
    access = await agent(ctx, project_id, "edit")
    turn = await turns.start(ctx.request.app, ctx.db, access.project, message, ctx.token, idem)
    return await turns.view(ctx.db, turn)


@call("GET", "/v1/agents/{project_id}/turns/{turn}", "get_turn", "build")
async def get_turn(ctx: Ctx, project_id: str, turn: str) -> dict[str, Any]:
    """One builder turn: its status and the builder's reply."""
    return await get_turn_view(ctx, project_id, turn)


async def get_turn_view(ctx: Ctx, project_id: str, turn_id: str) -> dict[str, Any]:
    access = await agent(ctx, project_id, "edit")
    turn = await ctx.db.get(BuilderTurn, turn_id)
    if turn is None or turn.project_id != access.project.id or turn.token_id != ctx.token.id:
        raise OutsideRefused(404, TURN_NOT_FOUND)
    return await turns.view(ctx.db, turn)


async def _tier(request: Request) -> str | None:
    """The body's optional `model_tier` (an empty body has none)."""
    raw = await request.body()
    if not raw.strip():
        return None
    try:
        body = await request.json()
    except ValueError:
        raise OutsideRefused(422, BAD_TIER) from None
    if not isinstance(body, dict):
        raise OutsideRefused(422, BAD_TIER)
    return _valid_tier(body.get("model_tier"))


def _valid_tier(tier: Any) -> str | None:
    if tier is not None and tier not in TIERS:
        raise OutsideRefused(422, BAD_TIER)
    return tier


APPROVE_PLAN_BODY = {
    "model_tier": "optional: small or standard, the model tier to build with",
}


@call("POST", "/v1/agents/{project_id}/plan/approve", APPROVE_PLAN, "build", body=APPROVE_PLAN_BODY)
async def approve_plan(ctx: Ctx, project_id: str) -> dict[str, Any]:
    """Approve the agent's latest plan and start its build."""
    tier = await _tier(ctx.request)
    return await approve_plan_view(ctx, project_id, tier)


async def _members(db: AsyncSession, lead: Project, latest: PrdVersion) -> dict[str, int]:
    """A team lead's drafted members (in its latest plan) and each one's latest plan version:
    the team's approval approves those versions too."""
    team = latest.data.get("team")
    members = team.get("members") if isinstance(team, dict) else None
    keys = [m.get("draftKey") for m in members or [] if isinstance(m, dict)]
    drafts = await drafts_of(db, lead.id)
    out: dict[str, int] = {}
    for key in keys:
        draft = drafts.get(key) if isinstance(key, str) else None
        version = await latest_version(db, draft.id) if draft is not None else None
        if draft is not None and version is not None:
            out[draft.id] = version.version
    return out


async def _risks(db: AsyncSession, project_id: str, latest: PrdVersion) -> list[str]:
    previous = await latest_approved(db, project_id)
    return risky_additions(previous.data if previous else None, latest.data)


async def _team_risks(db: AsyncSession, members: dict[str, int]) -> list[str]:
    """ "<member> adds <phrases>" for each drafted member whose plan adds risky actions."""
    out: list[str] = []
    for draft_id in members:
        draft = await db.get(Project, draft_id)
        version = await latest_version(db, draft_id)
        if draft is None or version is None:
            continue
        phrases = await _risks(db, draft_id, version)
        if phrases:
            name = version.data.get("name") or draft.title
            out.append(f"{name} adds {', '.join(phrases)}")
    return out


async def _refuse_early(db: AsyncSession, project: Project) -> None:
    """What the Studio's approval would refuse anyway, refused before any request is made."""
    if await turns.token_turn_open(db, project.id):
        raise OutsideRefused(409, turns.BUSY)  # a token turn could still make a new version
    if build_running(project.id) or project.status == "building":
        raise OutsideRefused(409, busy_message(project.id))
    if project.team_lead_id is not None and not await built_through_team(db, project):
        raise OutsideRefused(409, PART_OF_TEAM)  # a drafted member is approved with its team


async def _approve(
    owner: User, access: AgentAccess, request: Request, tier: str | None
) -> dict[str, Any]:
    """The Studio's approval as the owner: the agent's status and its build's, if one began."""
    await _refuse_early(access.scope.db, access.project)
    view = await approve_project(owner, None, access, request, ApproveBody(modelTier=tier))
    build = view.get("build")
    return {"status": view["status"], "build": {"status": build["status"]} if build else None}


async def approve_plan_view(
    ctx: Ctx, project_id: str, model_tier: str | None = None
) -> dict[str, Any]:
    tier = _valid_tier(model_tier)
    access = await agent(ctx, project_id, "edit")
    project, db = access.project, ctx.db
    await _refuse_early(db, project)
    latest = await latest_version(db, project.id)
    if ctx.token.confirm_risky and latest is not None and latest.approved_at is None:
        employee = latest.data.get("template") == EMPLOYEE or await is_employee(db, project.id)
        phrases = await _risks(db, project.id, latest)
        if employee or phrases:
            name = latest.data.get("name") or project.title
            n = latest.version
            members = await _members(db, project, latest)
            if employee:
                summary = f"Put plan version {n} of {name} live"
                team = await _team_risks(db, members)
                if team:
                    summary += f", with its team: {'; '.join(team)}"
            else:
                summary = f"Approve plan version {n} of {name}: adds {', '.join(phrases)}"
            pin: dict[str, Any] = {"plan": n}
            if members:
                pin["members"] = members
            payload = {"model_tier": tier}
            raise Requested(
                await requests.create(db, ctx.token, APPROVE_PLAN, project, summary, pin, payload)
            )
    # what the approval starts (a build, an AI employee's Hidden and Core tests) counts on the
    # token
    with acting_for(access.personal_token_id):
        return await _approve(ctx.owner, access, ctx.request, tier)


async def _plan_version(db: AsyncSession, project: Project, pin: dict) -> PrdVersion | None:
    return await db.scalar(
        select(PrdVersion).where(
            PrdVersion.project_id == project.id, PrdVersion.version == pin.get("plan")
        )
    )


async def _plan_stale(db: AsyncSession, project: Project, pin: dict, payload: dict) -> bool:
    """The plan moved on: a newer version, the pinned one approved already, or (for a team
    lead) a drafted member added, dropped or redrafted."""
    latest = await latest_version(db, project.id)
    if latest is None or latest.version != pin.get("plan") or latest.approved_at is not None:
        return True
    return await _members(db, project, latest) != (pin.get("members") or {})


async def _plan_changes(
    db: AsyncSession, project: Project, pin: dict, payload: dict
) -> list[str] | None:
    version = await _plan_version(db, project, pin)
    changed = (version.data or {}).get("changed") if version is not None else None
    return [c for c in changed if isinstance(c, str)] if isinstance(changed, list) else None


async def _approve_as_owner(
    app: FastAPI, owner: User, project: Project, pin: dict, payload: dict
) -> dict[str, Any]:
    """The approved request: the Studio's approval as the owner. A build or an employee's
    activation starts in the background, so this returns quickly."""
    async with app.state.sessionmaker() as db:
        project = await db.get(Project, project.id)
        if project is None or await _plan_stale(db, project, pin, payload):
            raise OutsideRefused(409, requests.OUT_OF_DATE)
        access = await person_access(db, owner, project, "edit")
        done = await _approve(
            owner, access, request_for(app), _valid_tier(payload.get("model_tier"))
        )
        await db.commit()
    return {"status": done["status"]}


requests.register(APPROVE_PLAN, _approve_as_owner, _plan_stale, changes=_plan_changes, edit=True)
