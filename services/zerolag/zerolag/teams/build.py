"""The team build: one approval of a lead's team plan builds the team.

`approve_team` (under the lead's row lock, from `approve_project`) re-checks the members,
approves the lead's plan and every draft that still needs building, adds a `TeamBuild` with
one step per member in plan order, commits, then runs `run_team_build` in the background.
New chat and io members build one after another (`start_build` then `run_build`, each in
short sessions of its own; no connection is held across a member's build), new AI employees
activate, and the lead activates last with its Can ask list set to every member. A failed
step stops the team build with a plain message on the lead's conversation; members already
built stay, and a retry resumes at the first unfinished step. On startup, team builds left
`building` by a restart are marked failed (`recover_team_builds`).
"""

import asyncio
import copy
import logging
from datetime import UTC, datetime
from typing import Any

from fastapi import FastAPI
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.accounts.models import User
from zerolag.builder.change import has_ready_build, is_built_agent, latest_approved
from zerolag.builder.loop import ERROR_MESSAGE
from zerolag.builder.models import PrdVersion, Project
from zerolag.builder.prd import TeamPlan
from zerolag.builder.tools import ui_message
from zerolag.employees.identity import activate
from zerolag.employees.models import Employee
from zerolag.generate import build as build_mod
from zerolag.generate.models import Build
from zerolag.handoffs.members import CanAskError, _member_of, members_for, name_of, set_can_ask
from zerolag.handoffs.models import CanAsk
from zerolag.outside import tokens
from zerolag.proxy.tokens import run_acting_for, token_kw
from zerolag.sharing.access import TOKEN
from zerolag.teams import MEMBER_NOT_FOUND, NEEDS_DEPLOY, TEAM_BUILD_FAILED, TEAM_READY
from zerolag.teams.drafts import check_team, drafts_of
from zerolag.teams.models import TeamBuild
from zerolag.versions.store import current_version

log = logging.getLogger(__name__)

PART_OF_TEAM = "This agent is part of a team plan. Approve the team instead."
NOTHING_TO_RETRY = "There's no team build to try again."
TEAM_BUSY = "Zerolag is already building this team."
LEAD_GONE = "The team's lead wasn't found."

# The leads whose team build runs in this process (recovery skips them).
_running: set[str] = set()


class TeamRefused(Exception):
    """The team can't be approved or retried; `str(exc)` is a plain sentence (HTTP 409)."""


def _now() -> datetime:
    return datetime.now(UTC)


def team_running(lead_project_id: str) -> bool:
    return lead_project_id in _running


async def _latest(db: AsyncSession, project_id: str) -> PrdVersion | None:
    return await db.scalar(
        select(PrdVersion)
        .where(PrdVersion.project_id == project_id)
        .order_by(PrdVersion.version.desc())
        .limit(1)
    )


async def built_through_team(db: AsyncSession, project: Project) -> bool:
    """A drafted member that has been built (or activated): from then on it is an agent like
    any other. Before that it is approved only with its team."""
    employee = await db.scalar(select(Employee.id).where(Employee.project_id == project.id))
    return employee is not None or await has_ready_build(db, project.id)


async def _built_at(db: AsyncSession, project_id: str, version: int) -> bool:
    """Whether plan `version` of the draft is already built (or the employee runs it)."""
    employee = await db.scalar(
        select(Employee.prd_version).where(Employee.project_id == project_id)
    )
    if employee is not None:
        return employee == version
    found = await db.scalar(
        select(Build.id)
        .where(
            Build.project_id == project_id,
            Build.candidate.is_(False),
            Build.status == "ready",
            Build.prd_version == version,
        )
        .limit(1)
    )
    return found is not None


async def _template(db: AsyncSession, project_id: str) -> str:
    row = await latest_approved(db, project_id) or await _latest(db, project_id)
    data = row.data if row is not None and isinstance(row.data, dict) else {}
    return str(data.get("template") or "")


async def approve_team(
    app: FastAPI,
    db: AsyncSession,
    lead: Project,
    latest: PrdVersion,
    personal_token_id: str | None = None,
    *,
    editor: User | None = None,
    kept: set[str] | frozenset[str] = frozenset(),
) -> None:
    """Approve the lead's team plan (`latest`) and start its team build. The caller holds the
    lead's row lock and has checked its state. Commits. Raises `TeamRefused`.
    `personal_token_id`: the personal token that approved it (its members' builds count
    toward the token's cap, a member out of its reach is not found, and the versions the
    team build makes are recorded as "token"). `editor`: the co-editor approving it: a member
    the owner didn't name (`kept`) must be one they can edit themselves (`check_team`)."""
    team = TeamPlan.model_validate(latest.data["team"])
    owner_id = lead.owner_id
    reach = await tokens.limited_reach(db, personal_token_id)
    refusal = await check_team(db, owner_id, lead.id, team, reach, editor=editor, kept=kept)
    if refusal is not None:
        raise TeamRefused(refusal)
    drafts = await drafts_of(db, lead.id)
    now = _now()
    payer_id = editor.id if editor is not None else None  # kept on the plan versions it approves
    steps: list[dict[str, Any]] = []
    for member in team.members:
        if member.agent_id is not None:
            found = await _member_of(db, owner_id, member.agent_id)
            if found is None:
                raise TeamRefused(MEMBER_NOT_FOUND)
            steps.append(
                _step(
                    None,
                    member.agent_id,
                    found.name,
                    await _template(db, member.agent_id),
                    "reuse",
                    "done",
                )
            )
            continue
        assert member.draft_key is not None  # check_team found the draft
        draft = drafts[member.draft_key]
        version = await _latest(db, draft.id)
        assert version is not None
        template = str(version.data.get("template") or "")
        action = "activate" if template == "employee" else "build"
        done = version.approved_at is not None and await _built_at(db, draft.id, version.version)
        if not done:
            if build_mod.build_running(draft.id) or draft.status == "building":
                raise TeamRefused(build_mod.busy_message(draft.id))
            version.approved_at = now
            version.payer_id = payer_id
        steps.append(
            _step(
                member.draft_key,
                draft.id,
                draft.title,
                template,
                action,
                "done" if done else "waiting",
            )
        )
    latest.approved_at = now
    latest.payer_id = payer_id
    lead.status = "building"
    row = TeamBuild(
        lead_project_id=lead.id, owner_id=owner_id, prd_version=latest.version, steps=steps
    )
    db.add(row)
    await db.commit()  # the team build's own sessions must see the rows
    spawn(
        app,
        lead.id,
        row.id,
        **token_kw(personal_token_id),
        payer_id=payer_id,
    )


async def end_dropped_team(db: AsyncSession, lead: Project, latest: PrdVersion) -> None:
    """The team plan owns the lead's Can ask list: when the employee plan being approved
    (`latest`) has no team but the active one had, the lead's Can ask rows go with the team
    (and with them the lead's larger per-task budget). The caller commits."""
    if latest.data.get("team") is not None:
        return
    active = await db.scalar(select(Employee.prd_version).where(Employee.project_id == lead.id))
    if active is None:
        return
    plan = await db.scalar(
        select(PrdVersion.data).where(
            PrdVersion.project_id == lead.id, PrdVersion.version == active
        )
    )
    if isinstance(plan, dict) and plan.get("team") is not None:
        await db.execute(delete(CanAsk).where(CanAsk.employee_project_id == lead.id))


def _step(
    key: str | None, project_id: str, name: str, kind: str, action: str, status: str
) -> dict[str, Any]:
    return {
        "key": key,
        "project_id": project_id,
        "name": name,
        "kind": kind,
        "action": action,
        "status": status,
        "error": None,
    }


async def retry_team(
    app: FastAPI, db: AsyncSession, lead: Project, payer_id: str | None = None
) -> TeamBuild:
    """Resume the lead's failed team build at its first unfinished step. The caller holds the
    lead's row lock. Commits. Raises `TeamRefused`. `payer_id`: whoever pressed Try again, when
    a co-editor (None: the owner): what it builds and the tests it writes are on them."""
    if team_running(lead.id) or lead.status == "building":
        raise TeamRefused(TEAM_BUSY)
    row = await latest_team_build(db, lead.id)
    if row is None or row.status != "failed":
        raise TeamRefused(NOTHING_TO_RETRY)
    approved = await db.scalar(
        select(PrdVersion).where(
            PrdVersion.project_id == lead.id, PrdVersion.version == row.prd_version
        )
    )
    plan = approved.data if approved is not None else None
    if isinstance(plan, dict) and plan.get("team") is not None:
        refusal = await check_team(
            db, lead.owner_id, lead.id, TeamPlan.model_validate(plan["team"])
        )
        if refusal is not None:
            raise TeamRefused(refusal)
    steps = copy.deepcopy(row.steps)
    for step in steps:
        if step["status"] != "done":
            step["status"], step["error"] = "waiting", None
    row.steps = steps
    row.status, row.error, row.ended_at = "building", None, None
    lead.status = "building"
    await db.commit()
    spawn(app, lead.id, row.id, payer_id=payer_id)
    return row


async def latest_team_build(db: AsyncSession, lead_project_id: str) -> TeamBuild | None:
    return await db.scalar(
        select(TeamBuild)
        .where(TeamBuild.lead_project_id == lead_project_id)
        .order_by(TeamBuild.created_at.desc(), TeamBuild.id.desc())
        .limit(1)
    )


def view(row: TeamBuild) -> dict[str, Any]:
    return {
        "status": row.status,
        "steps": [
            {
                **{k: s.get(k) for k in ("name", "kind", "action", "status", "error")},
                "agentId": s.get("project_id"),
            }
            for s in row.steps
        ],
        "error": row.error,
    }


def spawn(
    app: FastAPI,
    lead_project_id: str,
    team_build_id: str,
    personal_token_id: str | None = None,
    payer_id: str | None = None,
) -> None:
    """Run the team build in the background. It is one of the build tasks, so shutdown
    (`stop_builds`) cancels it like any build. `personal_token_id`: the personal token that
    started it (its spend counts toward the token's cap, and the versions it makes are
    recorded as "token"; else "owner"). `payer_id`: the co-editor who approved it (its
    members' builds are spent on their account, and its versions are recorded as theirs)."""
    _running.add(lead_project_id)
    actor = TOKEN if personal_token_id is not None else "editor" if payer_id else "owner"
    work = _run_tracked(app, lead_project_id, team_build_id, actor, payer_id)
    task = asyncio.create_task(run_acting_for(personal_token_id, work))
    build_mod._tasks.add(task)
    task.add_done_callback(build_mod._tasks.discard)


async def _run_tracked(
    app: FastAPI,
    lead_project_id: str,
    team_build_id: str,
    actor: str = "owner",
    payer_id: str | None = None,
) -> None:
    try:
        await run_team_build(app, team_build_id, actor, payer_id)
    finally:
        _running.discard(lead_project_id)


async def run_team_build(
    app: FastAPI, team_build_id: str, actor: str = "owner", payer_id: str | None = None
) -> None:
    """Run the team build's unfinished steps in order, then activate the lead. Never raises
    (except cancellation at shutdown: the team build stays `building`, and startup recovery
    marks it failed). `actor`: who approved it, recorded on the versions it makes;
    `payer_id`: the co-editor who did (named on them, and paying for its builds)."""
    try:
        await _run(app, team_build_id, actor, payer_id)
    except asyncio.CancelledError:
        raise
    except Exception:
        log.exception("team build %s failed", team_build_id)
        try:
            await _fail(app, team_build_id, None, ERROR_MESSAGE)
        except Exception:
            log.exception("could not record the failure of team build %s", team_build_id)


async def _run(app: FastAPI, team_build_id: str, actor: str, payer_id: str | None = None) -> None:
    async with app.state.sessionmaker() as s:
        row = await s.get(TeamBuild, team_build_id)
        if row is None or row.status != "building":
            return
        steps = copy.deepcopy(row.steps)
    for i, step in enumerate(steps):
        if step["status"] == "done":
            continue
        await _set_step(app, team_build_id, i, "running")
        try:
            if step["action"] in ("build", "activate") and await _already_done(
                app, step["project_id"]
            ):  # a restart came after the member finished, before its step was marked done
                error = None
            elif step["action"] == "build":
                error = await _build_member(app, step["project_id"], actor, payer_id)
            elif step["action"] == "activate":
                error = await _activate_member(app, step["project_id"], actor, payer_id)
            else:
                error = None
        except Exception:  # the member's step failed, not the lead's
            log.exception("team build %s: step %s failed", team_build_id, i)
            error = ERROR_MESSAGE
        if error is not None:
            await _fail(app, team_build_id, i, error)
            return
        await _set_step(app, team_build_id, i, "done")
    await _finish_lead(app, team_build_id, actor, payer_id)


async def _already_done(app: FastAPI, project_id: str) -> bool:
    """Whether the member is already built (or activated) at its latest approved plan."""
    async with app.state.sessionmaker() as s:
        approved = await latest_approved(s, project_id)
        return approved is not None and await _built_at(s, project_id, approved.version)


async def _set_step(app: FastAPI, team_build_id: str, index: int, status: str) -> None:
    async with app.state.sessionmaker() as s:
        row = await s.get(TeamBuild, team_build_id, with_for_update=True)
        if row is None:
            return
        steps = copy.deepcopy(row.steps)
        steps[index]["status"], steps[index]["error"] = status, None
        row.steps = steps
        await s.commit()


async def _build_member(
    app: FastAPI, project_id: str, actor: str, payer_id: str | None = None
) -> str | None:
    """Build the member's latest approved plan and wait for it: None when it is ready, else
    the build's plain error sentence."""
    started = ran = False
    try:
        async with app.state.sessionmaker() as s:
            project = await s.get(Project, project_id, with_for_update=True)
            approved = await latest_approved(s, project_id) if project is not None else None
            if project is None or approved is None:
                return MEMBER_NOT_FOUND
            keep = await is_built_agent(s, project)  # a change builds beside the live version
            try:
                build = await build_mod.start_build(
                    app,
                    s,
                    project,
                    approved.version,
                    keep_status=keep,
                    spawn=False,
                    payer_id=payer_id,
                )
            except build_mod.BuildConflict as exc:
                return str(exc)
            started, build_id = True, build.id
        ran = True
        # never raises; frees the slot; the version it makes is `actor`'s
        await build_mod.run_build(
            app, project_id, build_id, actor=actor, actor_id=payer_id, payer_id=payer_id
        )
    finally:
        if started and not ran:
            build_mod._running.discard(project_id)
    async with app.state.sessionmaker() as s:
        done = await s.get(Build, build_id)
        if done is not None and done.status == "ready":
            return None
        return (done.error if done is not None else None) or ERROR_MESSAGE


async def _activate_member(
    app: FastAPI, project_id: str, actor: str, payer_id: str | None = None
) -> str | None:
    """Activate the employee member at its latest approved plan."""
    async with app.state.sessionmaker() as s:
        project = await s.get(Project, project_id, with_for_update=True)
        approved = await latest_approved(s, project_id) if project is not None else None
        if project is None or approved is None:
            return MEMBER_NOT_FOUND
        before = await current_version(s, project_id)
        await activate(s, project, approved.version, actor=actor, actor_id=payer_id)
        project.status = "ready"
        after = await current_version(s, project_id)
        owner_id = project.owner_id
        await s.commit()
    await _after_activation(app, project_id, owner_id, before, after, payer_id)
    return None


async def _after_activation(
    app: FastAPI, project_id: str, owner_id: str, before, after, payer_id: str | None = None
) -> None:
    """What approving an employee plan does after commit: a new version closes stale
    improvements and writes the employee's tests when it has none (on `payer_id`, the
    co-editor who approved the team, when set). Never raises."""
    if after is None or (before is not None and after.id == before.id):
        return
    try:
        if before is not None:
            await build_mod.close_proposals(app, project_id)
        from zerolag.autonomy import pools  # pools run agents, which import the build

        pools.after_plan_version(
            app, project_id, owner_id, **({"payer_id": payer_id} if payer_id else {})
        )
    except Exception:
        log.exception("could not finish activating %s", project_id)


def _join(names: list[str]) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


async def _finish_lead(
    app: FastAPI, team_build_id: str, actor: str, payer_id: str | None = None
) -> None:
    async with app.state.sessionmaker() as s:
        row = await s.get(TeamBuild, team_build_id, with_for_update=True)
        if row is None:
            return
        lead = await _lead_of(s, row)
        if lead is None:  # deleted mid-build: settle the team build, never leave it building
            row.status, row.error, row.ended_at = "failed", LEAD_GONE, _now()
            await s.commit()
            return
        owner_id = row.owner_id
        before = await current_version(s, lead.id)
        await activate(s, lead, row.prd_version, actor=actor, actor_id=payer_id)
        try:
            await set_can_ask(s, owner_id, lead.id, [st["project_id"] for st in row.steps])
        except CanAskError as exc:
            await s.rollback()
            await _fail(app, team_build_id, None, exc.sentence)
            return
        after = await current_version(s, lead.id)
        lead.status = "ready"
        row.status, row.error, row.ended_at = "ready", None, _now()
        lead_name = await name_of(s, owner_id, lead.id)
        listed = await members_for(s, owner_id, lead.id)
        text = TEAM_READY.format(lead=lead_name, members=_join([m.name for m in listed]))
        waiting = [m.name for m in listed if m.kind == "agent" and not m.ready]
        if waiting:
            them_it = "it" if len(waiting) == 1 else "them"
            text += " " + NEEDS_DEPLOY.format(names=_join(waiting), lead=lead_name, them_it=them_it)
        lead.messages = [*lead.messages, ui_message("assistant", text)]  # reassign: JSON
        await s.commit()
        lead_id = lead.id
    await _after_activation(app, lead_id, owner_id, before, after, payer_id)


async def _lead_of(db: AsyncSession, row: TeamBuild) -> Project | None:
    return await db.get(Project, row.lead_project_id, with_for_update=True)


async def _fail(app: FastAPI, team_build_id: str, index: int | None, reason: str) -> None:
    """Record a failed step (or the lead's own failure, `index` None) and say so on the
    lead's conversation."""
    async with app.state.sessionmaker() as s:
        row = await s.get(TeamBuild, team_build_id, with_for_update=True)
        if row is None:
            return
        lead = await s.get(Project, row.lead_project_id, with_for_update=True)
        steps = copy.deepcopy(row.steps)
        if index is not None:
            steps[index]["status"], steps[index]["error"] = "failed", reason
            name = steps[index]["name"]
        else:
            name = await name_of(s, row.owner_id, row.lead_project_id)
        row.steps = steps
        row.status, row.ended_at = "failed", _now()
        row.error = TEAM_BUILD_FAILED.format(name=name, reason=reason)
        if lead is not None:
            await _settle_lead(s, lead)
            lead.messages = [*lead.messages, ui_message("assistant", row.error)]
        await s.commit()


async def _settle_lead(db: AsyncSession, lead: Project) -> None:
    """After a failed team build the lead stays usable: an active employee goes back to
    `ready` (it keeps running its earlier version and takes changes); a lead never activated
    goes back to `prd`, so it can be re-planned or approved again. The failed team build can
    still be retried. (Startup recovery may already have marked it `build_failed`.)"""
    if lead.status not in ("building", "build_failed"):
        return
    employee = await db.scalar(select(Employee.id).where(Employee.project_id == lead.id))
    lead.status = "ready" if employee is not None else "prd"


async def recover_team_builds(app: FastAPI) -> None:
    """On startup: team builds left `building` by a restart are failed (their unfinished
    step with it) with the build pipeline's interrupted sentence; retry resumes them."""
    async with app.state.sessionmaker() as s:
        rows = await s.scalars(select(TeamBuild).where(TeamBuild.status == "building"))
        for row in rows:
            if row.lead_project_id in _running:
                continue
            steps = copy.deepcopy(row.steps)
            for step in steps:
                if step["status"] == "running":
                    step["status"], step["error"] = "failed", build_mod.INTERRUPTED_MESSAGE
            row.steps = steps
            row.status, row.ended_at = "failed", _now()
            row.error = build_mod.INTERRUPTED_MESSAGE
            lead = await s.get(Project, row.lead_project_id)
            if lead is not None:
                await _settle_lead(s, lead)
                lead.messages = [
                    *lead.messages,
                    ui_message("assistant", build_mod.INTERRUPTED_MESSAGE),
                ]
        await s.commit()
