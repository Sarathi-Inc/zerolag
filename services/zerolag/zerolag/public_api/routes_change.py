"""`/v1` calls that change a built agent: start, keep and discard an improvement, revert to an
earlier version, and set an AI employee's Can ask list. Needs `build`. Each runs the Studio's
own logic as the token's person: the owner, or a co-editor for the improvement calls (revert
and Can ask stay the owner's).

With the token's `confirm_risky` on, keeping an improvement and reverting become confirmation
requests when the agent is an AI employee (its new version is live at once) or deployed and
running (it redeploys); a Can ask change does when the AI employee is active. The token's person
answers in Zerolag; approving runs the same logic as them (the owner, or a co-editor keeping an
improvement, their access decided again then), as the Studio's own button does, so a release
or a redeploy starts in the background as it does there. With it
off, the token's keep and revert run at once and are recorded as "token"."""

from typing import Any

from fastapi import FastAPI, Request
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.accounts.models import User
from zerolag.autonomy import pools
from zerolag.builder.models import Project
from zerolag.employees.models import Employee
from zerolag.generate.build import build_running, busy_message
from zerolag.handoffs import members
from zerolag.handoffs.members import CanAskError, Member
from zerolag.improve import gate, improver
from zerolag.improve import release as release_mod
from zerolag.improve import routes as improve_routes
from zerolag.improve.models import Improvement
from zerolag.improve.start import Refused as ImproveRefused
from zerolag.outside.keys import OutsideRefused
from zerolag.public_api import requests
from zerolag.public_api.body import created, json_body
from zerolag.public_api.core import (
    AGENT_NOT_FOUND,
    Ctx,
    Requested,
    agent,
    call,
    person_access,
    request_for,
)
from zerolag.runtime.models import AgentRuntime
from zerolag.sharing.access import AgentAccess, actor_of
from zerolag.versions import revert as reverting
from zerolag.versions import store as versions_store
from zerolag.versions.models import AgentVersion

KEEP = "keep_improvement"
REVERT = "revert_version"
CAN_ASK = "set_can_ask"
IMPROVEMENT_NOT_FOUND = "That improvement wasn't found."
BAD_KEEP = "`accept_warnings` must be true or false."
BAD_REASON = f"The reason must be text of at most {improver.MAX_REASON:,} characters."
BAD_VERSION = "The version must be a whole number of 1 or more."
BAD_MEMBERS = "`member_ids` must be a list of agent ids."


def _refused(e: ImproveRefused | reverting.Refused | CanAskError) -> OutsideRefused:
    if isinstance(e, reverting.Refused):
        return OutsideRefused(e.status, e.detail)
    return OutsideRefused(e.status, e.sentence)


async def _is_employee(db: AsyncSession, project_id: str) -> bool:
    found = await db.scalar(select(Employee.project_id).where(Employee.project_id == project_id))
    return found is not None


async def _running(db: AsyncSession, project_id: str) -> bool:
    status = await db.scalar(
        select(AgentRuntime.deployed_status).where(AgentRuntime.project_id == project_id)
    )
    return status == "running"


async def _goes_live(ctx: Ctx, project: Project) -> bool:
    """Whether the change reaches what is live: the token confirms risky changes and the agent
    is an AI employee or deployed and running."""
    if not ctx.token.confirm_risky:
        return False
    return await _is_employee(ctx.db, project.id) or await _running(ctx.db, project.id)


async def _current_number(db: AsyncSession, project_id: str) -> int | None:
    current = await versions_store.current_version(db, project_id)
    return current.number if current is not None else None


def _refuse_busy(project: Project) -> None:
    if build_running(project.id) or project.status == "building":
        raise OutsideRefused(409, busy_message(project.id))


# --- improvements ------------------------------------------------------------------------


async def _improvement(db: AsyncSession, project: Project, iid: str) -> Improvement:
    row = await db.scalar(
        select(Improvement).where(Improvement.id == iid, Improvement.project_id == project.id)
    )
    if row is None:
        raise OutsideRefused(404, IMPROVEMENT_NOT_FOUND)
    return row


@call("POST", "/v1/agents/{project_id}/improvements", "start_improvement", "build")
async def start_improvement(ctx: Ctx, project_id: str) -> Any:
    """Ask the improver for a better version of the agent."""
    return created(await start_improvement_view(ctx, project_id), 202)


async def start_improvement_view(ctx: Ctx, project_id: str) -> dict[str, Any]:
    access = await agent(ctx, project_id, "edit")
    out = await improve_routes.start_improvement(ctx.owner, None, access, ctx.request)
    return {"id": out["id"]}


DISCARD_IMPROVEMENT_BODY = {
    "reason": "optional text, up to 300 characters: why",
}


@call(
    "POST",
    "/v1/agents/{project_id}/improvements/{improvement}/discard",
    "discard_improvement",
    "build",
    body=DISCARD_IMPROVEMENT_BODY,
)
async def discard_improvement(ctx: Ctx, project_id: str, improvement: str) -> dict[str, Any]:
    """Discard an improvement the improver proposed."""
    body = await json_body(ctx.request, BAD_REASON)
    return await discard_improvement_view(ctx, project_id, improvement, body.get("reason"))


async def discard_improvement_view(
    ctx: Ctx, project_id: str, improvement_id: str, reason: Any = None
) -> dict[str, Any]:
    try:
        body = improve_routes.DiscardBody(reason=reason)
    except ValidationError:
        raise OutsideRefused(422, BAD_REASON) from None
    access = await agent(ctx, project_id, "edit")
    await _improvement(ctx.db, access.project, improvement_id)
    out = await improve_routes.discard_improvement(
        improvement_id, ctx.owner, None, access, ctx.request, body
    )
    return {"id": out["id"], "status": out["status"]}


KEEP_IMPROVEMENT_BODY = {
    "accept_warnings": "optional true or false (default false): keep it although its checks warned",
}


@call(
    "POST",
    "/v1/agents/{project_id}/improvements/{improvement}/keep",
    KEEP,
    "build",
    body=KEEP_IMPROVEMENT_BODY,
)
async def keep_improvement(ctx: Ctx, project_id: str, improvement: str) -> dict[str, Any]:
    """Keep an improvement: it becomes the agent's new version."""
    body = await json_body(ctx.request, BAD_KEEP)
    return await keep_improvement_view(
        ctx, project_id, improvement, body.get("accept_warnings", False)
    )


async def _keep(
    owner: User, access: AgentAccess, request: Request, iid: str, accept: bool
) -> dict[str, Any]:
    """The Studio's Approve as the owner, recorded as "token" when `access` carries the token
    (a direct keep): the agent's version now, and for an AI employee what happens next (its
    shadow or canary), else None."""
    body = improve_routes.ApproveBody(acceptWarnings=accept)
    out = await improve_routes.approve_improvement(iid, owner, None, access, request, body)
    return {"version": out["current"], "notice": out.get("notice")}


def _warnings(settings: Any, row: Improvement) -> list[str]:
    """The release check's warnings on the proposal, as the Studio words them (a Level 7
    proposal, made before the gate, has none)."""
    if row.gate_passed is None:
        return []
    _blocking, warnings = release_mod.gate_failed(row, release_mod.scorecard(settings, row))
    return [gate.RULE_TEXT[w] for w in warnings]


async def _refuse_keep_early(
    ctx: Ctx, project: Project, row: Improvement, accept: bool
) -> list[str]:
    """What the release would refuse anyway, refused before any request is made. Returns the
    warnings the keep accepts."""
    if row.status != "review":
        raise OutsideRefused(409, release_mod.NOT_IN_REVIEW)
    settings = ctx.request.app.state.settings
    card = release_mod.scorecard(settings, row)
    if (blocked := release_mod.blocked_sentence(row, card)) is not None:
        raise OutsideRefused(409, blocked)
    warnings = _warnings(settings, row)
    if warnings and not accept:
        raise OutsideRefused(409, gate.GATE_WARNINGS.format(list="; ".join(warnings)))
    _refuse_busy(project)
    current = await versions_store.current_version(ctx.db, project.id)
    if current is None or current.id != row.base_version_id:
        try:  # closed as the Studio closes it
            await release_mod.refuse_closed(
                ctx.request.app, ctx.db, row, release_mod.STALE_REASON, release_mod.STALE
            )
        except ImproveRefused as e:
            raise _refused(e) from None
    return warnings


async def keep_improvement_view(
    ctx: Ctx, project_id: str, improvement_id: str, accept_warnings: Any = False
) -> dict[str, Any]:
    if not isinstance(accept_warnings, bool):
        raise OutsideRefused(422, BAD_KEEP)
    access = await agent(ctx, project_id, "edit")
    project, db = access.project, ctx.db
    row = await _improvement(db, project, improvement_id)
    if await _goes_live(ctx, project):
        accepted = await _refuse_keep_early(ctx, project, row, accept_warnings)
        name = await members.name_of(db, ctx.owner.id, project.id)
        pin = {"improvement": row.id, "base": await _current_number(db, project.id)}
        # the warnings it accepts, as the owner is shown them: nothing else is accepted
        payload = {"accept_warnings": accept_warnings, "accepted": accepted}
        summary = f"Keep the improvement to {name}"
        if accepted:
            summary += f", accepting: {'; '.join(accepted)}"
        raise Requested(await requests.create(db, ctx.token, KEEP, project, summary, pin, payload))
    return await _keep(ctx.owner, access, ctx.request, row.id, accept_warnings)


async def _keep_stale(db: AsyncSession, project: Project, pin: dict, payload: dict) -> bool:
    """The improvement left review, or the agent's current version isn't its base any more."""
    row = await db.get(Improvement, str(pin.get("improvement")))
    if row is None or row.project_id != project.id or row.status != "review":
        return True
    return await _current_number(db, project.id) != pin.get("base")


def _accepted(payload: dict) -> list[str]:
    accepted = payload.get("accepted")
    return [w for w in accepted if isinstance(w, str)] if isinstance(accepted, list) else []


async def _keep_changes(
    db: AsyncSession, project: Project, pin: dict, payload: dict
) -> list[str] | None:
    """The release check's warnings the owner accepts by approving, if any."""
    return _accepted(payload) or None


async def _keep_as_owner(
    app: FastAPI, owner: User, project: Project, pin: dict, payload: dict
) -> dict[str, Any]:
    async with app.state.sessionmaker() as db:
        project = await db.get(Project, project.id)
        if project is None or await _keep_stale(db, project, pin, payload):
            raise OutsideRefused(409, requests.OUT_OF_DATE)
        row = await db.get(Improvement, str(pin["improvement"]))
        accepted = _accepted(payload)
        assert row is not None  # not stale
        if not set(_warnings(app.state.settings, row)) <= set(accepted):
            raise OutsideRefused(409, requests.OUT_OF_DATE)  # a warning the owner wasn't shown
        access = await person_access(db, owner, project, "edit")
        accept = payload.get("accept_warnings") is True and bool(accepted)
        done = await _keep(owner, access, request_for(app), str(pin["improvement"]), accept)
        await db.commit()
    return done


# --- revert ------------------------------------------------------------------------------


REVERT_VERSION_BODY = {
    "version": "whole number, 1 or more: the version to go back to",
}


@call("POST", "/v1/agents/{project_id}/versions/revert", REVERT, "build", body=REVERT_VERSION_BODY)
async def revert_version(ctx: Ctx, project_id: str) -> dict[str, Any]:
    """Go back to one of the agent's earlier versions."""
    body = await json_body(ctx.request, BAD_VERSION)
    return await revert_version_view(ctx, project_id, body.get("version"))


def _version(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise OutsideRefused(422, BAD_VERSION)
    return value


async def _refuse_revert_early(db: AsyncSession, project: Project, number: int) -> None:
    """What `revert_to` would refuse anyway (its sentences), before any request is made."""
    _refuse_busy(project)
    version = await db.scalar(
        select(AgentVersion).where(
            AgentVersion.project_id == project.id, AgentVersion.number == number
        )
    )
    if version is None:
        raise OutsideRefused(404, f"No version {number} for this agent.")
    current = await versions_store.current_version(db, project.id)
    if current is not None and current.id == version.id:
        raise OutsideRefused(409, f"v{number} is already the current version.")
    if version.build_id is None:
        runs_on = await db.scalar(
            select(Employee.prd_version).where(Employee.project_id == project.id)
        )
        if version.prd_version != runs_on:
            raise OutsideRefused(409, reverting.OLDER_PLAN)


async def _revert(
    app: FastAPI, project_id: str, number: int, expect: int | None = None, actor: str = "owner"
) -> dict[str, Any]:
    """The Studio's revert as `actor`: the owner (an approved request), or "token" when the
    token reverts directly (it locks the agent in its own session, and starts a deployed
    agent's redeploy in the background)."""
    try:
        await reverting.revert_to(app, project_id, number, actor, None, expect_current=expect)
    except reverting.Refused as e:
        if e.moved:
            raise OutsideRefused(409, requests.OUT_OF_DATE) from None
        raise _refused(e) from None
    return {"version": number}


async def revert_version_view(ctx: Ctx, project_id: str, version: Any) -> dict[str, Any]:
    number = _version(version)
    access = await agent(ctx, project_id, "owner")
    project, db = access.project, ctx.db
    await _refuse_revert_early(db, project, number)
    if await _goes_live(ctx, project):
        name = await members.name_of(db, ctx.owner.id, project.id)
        pin = {"current": await _current_number(db, project.id)}
        summary = f"Revert {name} to version {number}"
        raise Requested(
            await requests.create(db, ctx.token, REVERT, project, summary, pin, {"version": number})
        )
    await db.commit()  # revert_to locks the agent in its own transaction
    return await _revert(ctx.request.app, project.id, number, actor=actor_of(access))


async def _revert_stale(db: AsyncSession, project: Project, pin: dict, payload: dict) -> bool:
    return await _current_number(db, project.id) != pin.get("current")


async def _revert_as_owner(
    app: FastAPI, owner: User, project: Project, pin: dict, payload: dict
) -> dict[str, Any]:
    expect = pin.get("current")
    if not isinstance(expect, int):  # no current version when asked: nothing to hold it to
        async with app.state.sessionmaker() as db:
            if await _revert_stale(db, project, pin, payload):
                raise OutsideRefused(409, requests.OUT_OF_DATE)
    return await _revert(app, project.id, _version(payload.get("version")), expect)


# --- Can ask -----------------------------------------------------------------------------


def _member(m: Member) -> dict[str, Any]:
    return {"id": m.project_id, "name": m.name, "kind": m.kind, "ready": m.ready}


async def _listed(db: AsyncSession, owner_id: str, project_id: str) -> list[str]:
    return [m.project_id for m in await members.members_for(db, owner_id, project_id)]


async def _set_can_ask(
    app: FastAPI, db: AsyncSession, owner_id: str, project_id: str, ids: list[str]
) -> dict[str, Any]:
    """The Studio's Can ask change as the owner (`put_can_ask`): committed, and a lead with
    someone new to ask gets its Core test topped up in the background."""
    before = set(await _listed(db, owner_id, project_id))
    try:
        listed = await members.set_can_ask(db, owner_id, project_id, ids)
    except CanAskError as e:
        raise _refused(e) from None
    out = {"members": [_member(m) for m in listed]}
    await db.commit()
    if {m.project_id for m in listed} != before:
        pools.top_up_handoff_case(app, project_id, owner_id)
    return out


SET_CAN_ASK_BODY = {
    "member_ids": "list of agent ids: the agents this AI employee may hand work to",
}


@call("PUT", "/v1/agents/{project_id}/can-ask", CAN_ASK, "build", body=SET_CAN_ASK_BODY)
async def set_can_ask(ctx: Ctx, project_id: str) -> dict[str, Any]:
    """Choose which of your agents this AI employee may hand work to."""
    body = await json_body(ctx.request, BAD_MEMBERS)
    return await set_can_ask_view(ctx, project_id, body.get("member_ids"))


def _within(out: dict[str, Any], reach: list[str] | None) -> dict[str, Any]:
    """The answer as the token sees it: only the members in its reach (None: all agents)."""
    if reach is None:
        return out
    return {**out, "members": [m for m in out["members"] if m["id"] in reach]}


async def set_can_ask_view(ctx: Ctx, project_id: str, member_ids: Any) -> dict[str, Any]:
    """The token sets the list as far as it reaches: members it doesn't reach stay listed,
    and the answer names only those it reaches."""
    if not isinstance(member_ids, list) or not all(isinstance(i, str) for i in member_ids):
        raise OutsideRefused(422, BAD_MEMBERS)
    access = await agent(ctx, project_id, "owner")
    project, db, token, owner_id = access.project, ctx.db, ctx.token, ctx.owner.id
    reach = None if token.all_agents else list(token.project_ids or [])
    if reach is not None:
        if any(i not in reach for i in member_ids):
            raise OutsideRefused(404, AGENT_NOT_FOUND)
        kept = [i for i in await _listed(db, owner_id, project.id) if i not in reach]
        member_ids = [*member_ids, *kept]
    try:
        employee = await members.owned_employee_project(db, owner_id, project.id)
    except CanAskError as e:
        raise _refused(e) from None
    if token.confirm_risky and employee.status == "active":
        trial = await db.begin_nested()  # the Studio's checks, with nothing kept
        try:
            await members.set_can_ask(db, owner_id, project.id, member_ids)
        except CanAskError as e:
            raise _refused(e) from None
        finally:
            await trial.rollback()
        name = await members.name_of(db, owner_id, project.id)
        pin = {"members": sorted(await _listed(db, owner_id, project.id))}
        summary = f"Change who {name} can ask"
        payload: dict[str, Any] = {"member_ids": list(member_ids)}
        if reach is not None:  # the result names only the members the token reaches
            payload["reach"] = reach
        raise Requested(await requests.create(db, token, CAN_ASK, project, summary, pin, payload))
    return _within(await _set_can_ask(ctx.request.app, db, owner_id, project.id, member_ids), reach)


async def _can_ask_stale(db: AsyncSession, project: Project, pin: dict, payload: dict) -> bool:
    return sorted(await _listed(db, project.owner_id, project.id)) != pin.get("members")


async def _can_ask_as_owner(
    app: FastAPI, owner: User, project: Project, pin: dict, payload: dict
) -> dict[str, Any]:
    ids = payload.get("member_ids")
    if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
        raise OutsideRefused(422, BAD_MEMBERS)
    async with app.state.sessionmaker() as db:
        project = await db.get(Project, project.id)
        if project is None or await _can_ask_stale(db, project, pin, payload):
            raise OutsideRefused(409, requests.OUT_OF_DATE)
        reach = payload.get("reach")  # the result is the token's to read
        shown = reach if isinstance(reach, list) else None
        return _within(await _set_can_ask(app, db, owner.id, project.id, ids), shown)


requests.register(KEEP, _keep_as_owner, _keep_stale, changes=_keep_changes, edit=True)
requests.register(REVERT, _revert_as_owner, _revert_stale)
requests.register(CAN_ASK, _can_ask_as_owner, _can_ask_stale)
