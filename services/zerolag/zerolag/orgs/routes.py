"""The organisation API: who is in it, invites, roles and departments.

Everything is scoped to the signed-in person's own organisation; another organisation's
invite, member or department is a 404. Members see colleagues' emails and roles (membership
information), never anyone's agents, memory, knowledge or connections. Writes are committed
before the response is sent."""

from collections import defaultdict
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.accounts.deps import Db, current_user
from zerolag.accounts.models import User
from zerolag.accounts.routes import valid_email
from zerolag.assistant.routes import session_only
from zerolag.http import require_json
from zerolag.orgs import service
from zerolag.orgs.models import Department, DepartmentMember, Organisation, OrgInvite, OrgMember
from zerolag.orgs.service import OrgError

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
async def get_organisation(db: Db, user: Person) -> dict:
    try:
        mine = await service.membership(db, user.id)
    except OrgError as e:
        raise _refuse(e) from None
    org = await db.get(Organisation, mine.org_id)
    rows = (
        await db.execute(
            select(OrgMember, User.email)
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
    invites: list[dict] = []
    if mine.role == "admin":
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
    return {
        "id": org.id,
        "name": org.name,
        "role": mine.role,
        "members": [
            {
                "user_id": m.user_id,
                "email": email,
                "role": m.role,
                "departments": in_departments[m.user_id],
            }
            for m, email in rows
        ],
        "departments": departments,
        "invites": invites,
    }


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
async def accept_invite(invite_id: str, db: Db, user: Person) -> dict:
    try:
        m = await service.accept(db, user, invite_id)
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
