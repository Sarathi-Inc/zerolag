"""The organisation API: who is in it, invites, roles and departments.

Everything is scoped to the signed-in person's own organisation; another organisation's
invite, member or department is a 404. Members see colleagues' emails and roles (membership
information), never anyone's agents, memory, knowledge or connections. Admins also see the
organisation's budget and each person's share and today's spend total: never a breakdown by
agent, thread or tool. Writes are committed before the response is sent."""

import logging
from collections import defaultdict
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.accounts.deps import Db, current_user
from zerolag.accounts.models import User
from zerolag.accounts.routes import valid_email
from zerolag.assistant.routes import session_only
from zerolag.config import Settings
from zerolag.http import require_json
from zerolag.orgs import handover, service
from zerolag.orgs.models import Department, DepartmentMember, Organisation, OrgInvite, OrgMember
from zerolag.orgs.service import OrgError
from zerolag.proxy.limits import effective_cap, org_spent_this_month, org_spent_today, spent_today

log = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/organisation", tags=["organisation"], dependencies=[Depends(session_only)]
)
Json = Depends(require_json)
Person = Annotated[User, Depends(current_user)]
Role = Literal["admin", "member"]


class NameIn(BaseModel):
    name: str


class InviteIn(BaseModel):
    email: str
    role: Role

    @field_validator("email")
    @classmethod
    def _email(cls, v: str) -> str:
        return valid_email(v)


class RoleIn(BaseModel):
    role: Role


class UserIdsIn(BaseModel):
    user_ids: list[str]


class HandoverIn(BaseModel):
    to_user_id: str
    project_ids: list[str] = Field(default_factory=list, max_length=100)
    skill_ids: list[str] = Field(default_factory=list, max_length=100)


# A person's daily share: dollars with two decimals, the same range the platform admin sets.
_SHARE = Field(ge=0, le=10000, decimal_places=2)


class ShareIn(BaseModel):
    daily_cap_usd: Annotated[Decimal, _SHARE] | None  # None: back to the default


def _money(x: Decimal) -> str:
    return f"{x:.2f}"


async def _spend_fields(
    db: AsyncSession, org: Organisation, person: User, settings: Settings, now: datetime
) -> dict:
    """What an admin sees of a member's money: their share, the most it can be set to, and
    today's spend total, only."""
    ceiling = service.share_ceiling(org, settings.default_daily_cap_usd, person)
    return {
        "share_usd": _money(effective_cap(person, settings)),
        "share_ceiling_usd": _money(ceiling),
        "share_is_default": person.daily_cap_usd is None,
        "spent_today": _money(await spent_today(db, person.id, now, tz=person.timezone)),
    }


async def _budget_out(
    db: AsyncSession, org: Organisation, settings: Settings, now: datetime
) -> dict:
    return {
        "share_ceiling_usd": _money(service.share_ceiling(org, settings.default_daily_cap_usd)),
        "daily_cap_usd": None if org.daily_cap_usd is None else _money(org.daily_cap_usd),
        "monthly_cap_usd": None if org.monthly_cap_usd is None else _money(org.monthly_cap_usd),
        "spent_today": _money(await org_spent_today(db, org.id, now)),
        "spent_this_month": _money(await org_spent_this_month(db, org.id, now)),
    }


def _refuse(e: OrgError) -> HTTPException:
    return HTTPException(status_code=e.status, detail=e.detail)


def _invite_out(inv: OrgInvite) -> dict:
    return {
        "id": inv.id,
        "email": inv.email,
        "role": inv.role,
        "created_at": inv.created_at.isoformat(),
        "expires_at": inv.expires_at.isoformat(),
    }


async def _department_out(db: AsyncSession, d: Department, org_id: str) -> dict:
    if d.is_default:  # Everyone has no rows: every member is in it
        ids = await db.scalars(select(OrgMember.user_id).where(OrgMember.org_id == org_id))
    else:
        ids = await db.scalars(
            select(DepartmentMember.user_id).where(DepartmentMember.department_id == d.id)
        )
    return {"id": d.id, "name": d.name, "is_default": d.is_default, "member_ids": sorted(ids)}


@router.get("")
async def get_organisation(request: Request, db: Db, user: Person) -> dict:
    try:
        mine = await service.membership(db, user.id)
    except OrgError as e:
        raise _refuse(e) from None
    org = await db.get(Organisation, mine.org_id)
    rows = (
        await db.execute(
            select(OrgMember, User)
            .join(User, User.id == OrgMember.user_id)
            .where(OrgMember.org_id == org.id)
            .order_by(OrgMember.joined_at, User.email)
        )
    ).all()
    deps = list(
        await db.scalars(
            select(Department)
            .where(Department.org_id == org.id)
            .order_by(Department.is_default.desc(), Department.name)
        )
    )
    departments = [await _department_out(db, d, org.id) for d in deps]
    in_departments: dict[str, list[str]] = defaultdict(list)
    for d in departments:
        for uid in d["member_ids"]:
            in_departments[uid].append(d["id"])
    admin = mine.role == "admin"
    settings = request.app.state.settings
    now = datetime.now(UTC)
    members = []
    for m, person in rows:
        row = {
            "user_id": m.user_id,
            "email": person.email,
            "role": m.role,
            "departments": in_departments[m.user_id],
        }
        if admin:
            row |= await _spend_fields(db, org, person, settings, now)
        members.append(row)
    invites: list[dict] = []
    if admin:
        pending = await db.scalars(
            select(OrgInvite)
            .where(
                OrgInvite.org_id == org.id,
                OrgInvite.accepted_at.is_(None),
                OrgInvite.revoked_at.is_(None),
            )
            .order_by(OrgInvite.created_at)
        )
        invites = [_invite_out(i) for i in pending if service._live(i)]
    out = {
        "id": org.id,
        "name": org.name,
        "role": mine.role,
        "members": members,
        "departments": departments,
        "invites": invites,
    }
    if admin:
        out["budget"] = await _budget_out(db, org, settings, now)
    return out


@router.patch("", dependencies=[Json])
async def rename_organisation(body: NameIn, db: Db, user: Person) -> dict:
    try:
        org = await service.rename_organisation(db, user, body.name)
    except OrgError as e:
        raise _refuse(e) from None
    out = {"id": org.id, "name": org.name}
    await db.commit()
    return out


@router.post("/invites", status_code=201, dependencies=[Json])
async def invite(body: InviteIn, db: Db, user: Person) -> dict:
    try:
        inv = await service.invite(db, user, body.email, body.role)
    except OrgError as e:
        raise _refuse(e) from None
    out = _invite_out(inv)
    await db.commit()
    return out


@router.delete("/invites/{invite_id}", status_code=204)
async def revoke_invite(invite_id: str, db: Db, user: Person) -> Response:
    try:
        await service.revoke_invite(db, user, invite_id)
    except OrgError as e:
        raise _refuse(e) from None
    await db.commit()
    return Response(status_code=204)


@router.post("/invites/{invite_id}/accept", dependencies=[Json])
async def accept_invite(invite_id: str, request: Request, db: Db, user: Person) -> dict:
    try:
        m = await service.accept(
            db, user, invite_id, request.app.state.settings.default_daily_cap_usd
        )
    except OrgError as e:
        raise _refuse(e) from None
    out = {"id": m.org_id, "role": m.role}
    await db.commit()
    return out


@router.post("/invites/{invite_id}/decline", status_code=204, dependencies=[Json])
async def decline_invite(invite_id: str, db: Db, user: Person) -> Response:
    try:
        await service.decline(db, user, invite_id)
    except OrgError as e:
        raise _refuse(e) from None
    await db.commit()
    return Response(status_code=204)


@router.patch("/members/{user_id}", dependencies=[Json])
async def set_role(user_id: str, body: RoleIn, db: Db, user: Person) -> dict:
    try:
        m = await service.set_role(db, user, user_id, body.role)
    except OrgError as e:
        raise _refuse(e) from None
    out = {"user_id": m.user_id, "role": m.role}
    await db.commit()
    return out


@router.put("/members/{user_id}/share", dependencies=[Json])
async def set_share(user_id: str, body: ShareIn, request: Request, db: Db, user: Person) -> dict:
    try:
        settings = request.app.state.settings
        person = await service.set_share(
            db, user, user_id, body.daily_cap_usd, settings.default_daily_cap_usd
        )
    except OrgError as e:
        raise _refuse(e) from None
    m = await service.membership(db, person.id)
    out = {
        "user_id": person.id,
        "email": person.email,
        "role": m.role,
        "departments": [d.id for d in await service.departments_of(db, person.id)],
    }
    org = await db.get(Organisation, m.org_id)
    out |= await _spend_fields(db, org, person, settings, datetime.now(UTC))
    await db.commit()
    return out


@router.delete("/members/{user_id}", status_code=204)
async def remove_member(user_id: str, db: Db, user: Person) -> Response:
    try:
        await service.remove_member(db, user, user_id)
    except OrgError as e:
        raise _refuse(e) from None
    await db.commit()
    return Response(status_code=204)


@router.post("/leave", status_code=204, dependencies=[Json])
async def leave(db: Db, user: Person) -> Response:
    try:
        await service.leave(db, user)
    except OrgError as e:
        raise _refuse(e) from None
    await db.commit()
    return Response(status_code=204)


@router.post("/departments", status_code=201, dependencies=[Json])
async def create_department(body: NameIn, db: Db, user: Person) -> dict:
    try:
        d = await service.create_department(db, user, body.name)
    except OrgError as e:
        raise _refuse(e) from None
    out = await _department_out(db, d, d.org_id)
    await db.commit()
    return out


@router.patch("/departments/{department_id}", dependencies=[Json])
async def rename_department(department_id: str, body: NameIn, db: Db, user: Person) -> dict:
    try:
        d = await service.rename_department(db, user, department_id, body.name)
    except OrgError as e:
        raise _refuse(e) from None
    out = await _department_out(db, d, d.org_id)
    await db.commit()
    return out


@router.delete("/departments/{department_id}", status_code=204)
async def delete_department(department_id: str, db: Db, user: Person) -> Response:
    try:
        await service.delete_department(db, user, department_id)
    except OrgError as e:
        raise _refuse(e) from None
    await db.commit()
    return Response(status_code=204)


@router.put("/departments/{department_id}/members", dependencies=[Json])
async def set_department_members(department_id: str, body: UserIdsIn, db: Db, user: Person) -> dict:
    try:
        ids = await service.set_department_members(db, user, department_id, body.user_ids)
    except OrgError as e:
        raise _refuse(e) from None
    d = await db.get(Department, department_id)
    out = {"id": d.id, "name": d.name, "is_default": d.is_default, "member_ids": sorted(ids)}
    await db.commit()
    return out


@router.get("/former-members")
async def former_members(db: Db, user: Person) -> list[dict]:
    """People who left the organisation and still own things shared with it (admins only)."""
    try:
        out = await handover.former_members(db, user)
    except OrgError as e:
        raise _refuse(e) from None
    await db.commit()  # release the organisation lock
    return out


@router.get("/members/{user_id}/handover")
async def handover_candidates(user_id: str, db: Db, user: Person) -> dict:
    """What of this person's (a member, or someone who left) can be handed over: the agents,
    AI employees (with their team members) and skills shared with the organisation."""
    try:
        out = await handover.handover_candidates(db, user, user_id)
    except OrgError as e:
        raise _refuse(e) from None
    await db.commit()  # release the organisation lock
    return out


@router.post("/members/{user_id}/handover", dependencies=[Json])
async def hand_over(user_id: str, body: HandoverIn, request: Request, db: Db, user: Person) -> dict:
    app = request.app
    try:
        done = await handover.hand_over(
            db,
            user,
            user_id,
            body.to_user_id,
            body.project_ids,
            body.skill_ids,
            deploying=frozenset(app.state.deploys),
        )
    except OrgError as e:
        raise _refuse(e) from None
    out = {
        "message": handover.handed_over(done.receiver_email),
        "project_ids": done.project_ids,
        "skill_ids": done.skill_ids,
    }
    await db.commit()
    try:
        await handover.catch_up_shares(
            app.state.sessionmaker, user_id, body.to_user_id, done.project_ids, done.skill_ids
        )
    except Exception:  # the handover is committed: answer it, and still clean up after it
        log.exception("could not catch up late shares after a handover from %s", user_id)
    await _after_handover(app, user_id, done.project_ids)
    return out


async def _after_handover(app, giver_id: str, project_ids: list[str]) -> None:
    """After the commit: the giver's previews of the moved agents stop, and each deployed one
    is redeployed on the build it runs (same key, same address) under the receiver. Its traffic
    already bills the receiver (the runtime's owner); a redeploy that can't start now (Docker
    down, a deploy in flight) leaves that for the next deploy."""
    from zerolag.runtime import deploy, preview
    from zerolag.runtime.models import AgentRuntime

    for pid in project_ids:
        try:
            await preview.stop_preview(app, pid, person_id=giver_id)
        except Exception:
            log.exception("could not stop the giver's preview of %s", pid)
    async with app.state.sessionmaker() as s:
        running = (
            await s.execute(
                select(AgentRuntime.project_id, AgentRuntime.deployed_build_id).where(
                    AgentRuntime.project_id.in_(project_ids),
                    AgentRuntime.deployed_status == "running",
                    AgentRuntime.deployed_build_id.is_not(None),
                )
            )
        ).all()
    for pid, build_id in running:
        try:
            await deploy._start_deploy(app, pid, False, build_id=build_id)
        except Exception as e:  # noqa: BLE001 - the handover is done; the redeploy can wait
            log.warning("could not redeploy agent %s after a handover: %r", pid, e)
