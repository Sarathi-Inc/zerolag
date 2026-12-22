from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select

from zerolag.accounts import invites, service
from zerolag.accounts.admin import is_admin, is_founding_admin
from zerolag.accounts.deps import Db, require_admin
from zerolag.accounts.models import User
from zerolag.accounts.routes import _EMAIL_RE
from zerolag.http import require_json
from zerolag.orgs import service as org_service
from zerolag.orgs.models import Organisation, OrgMember
from zerolag.proxy.limits import (
    effective_cap,
    monthly_cap,
    org_spent_this_month,
    org_spent_today,
    spent_this_month,
    spent_today,
)

# Both checks sit on the router, so a new route can't forget them: the CSRF guard first (it
# only looks at body-carrying methods), then admins only.
router = APIRouter(
    prefix="/api/admin", dependencies=[Depends(require_json), Depends(require_admin)]
)

Admin = Annotated[User, Depends(require_admin)]
_CAP = Field(ge=0, le=10000)


class InviteIn(BaseModel):
    email: str


class UserPatch(BaseModel):
    is_admin: bool | None = None
    disabled: bool | None = None
    daily_cap_usd: Annotated[Decimal, _CAP] | None = None
    monthly_cap_usd: Annotated[Decimal, _CAP] | None = None


# An organisation's totals: dollars with two decimals.
_ORG_CAP = Field(ge=0, le=100000, decimal_places=2)


class OrgPatch(BaseModel):
    daily_cap_usd: Annotated[Decimal, _ORG_CAP] | None = None
    monthly_cap_usd: Annotated[Decimal, _ORG_CAP] | None = None


class OrgAdminIn(BaseModel):
    user_id: str


_FOUNDING_ONLY = "Only founding admins can change spending limits."
_NO_ORG = "No such organisation."
_HAS_ADMIN = "This organisation already has a working admin."
_NOT_ENABLED_MEMBER = "Choose an enabled member of this organisation."


def _money(x: Decimal) -> str:
    return f"{x:.2f}"


async def _row(db, user: User, settings, now: datetime) -> dict:
    cap = monthly_cap(user, settings)
    return {
        "id": user.id,
        "email": user.email,
        "created_at": user.created_at,
        "is_admin": is_admin(user, settings),
        "is_founding_admin": is_founding_admin(user, settings),
        "disabled": user.disabled_at is not None,
        "daily_cap_usd": _money(effective_cap(user, settings)),
        "daily_cap_is_default": user.daily_cap_usd is None,
        "monthly_cap_usd": None if cap is None else _money(cap),
        "monthly_cap_is_default": user.monthly_cap_usd is None,
        "spent_today_usd": _money(await spent_today(db, user.id, now, tz=user.timezone)),
        "spent_month_usd": _money(await spent_this_month(db, user.id, now, tz=user.timezone)),
    }


@router.get("/invites")
async def list_invites(db: Db) -> dict:
    return {"invites": await invites.list_invites(db)}


@router.post("/invites", status_code=201)
async def add_invite(body: InviteIn, admin: Admin, db: Db) -> dict:
    email = service.normalize_email(body.email)
    if len(email) > 254 or not _EMAIL_RE.match(email):
        raise HTTPException(400, "Enter a valid email address.")
    invite = await invites.add_invite(db, email, admin)
    return next(i for i in await invites.list_invites(db) if i["email"] == invite.email)


@router.delete("/invites/{email}", status_code=204)
async def remove_invite(email: str, db: Db) -> None:
    if not await invites.remove_invite(db, email):
        raise HTTPException(404, "That email isn't invited.")


@router.get("/users")
async def list_users(request: Request, db: Db) -> dict:
    settings, now = request.app.state.settings, datetime.now(UTC)
    users = (await db.scalars(select(User).order_by(User.created_at, User.id))).all()
    # One spend lookup pair per user: fine for a small team; group the queries if it grows.
    return {"users": [await _row(db, u, settings, now) for u in users]}


@router.patch("/users/{user_id}")
async def patch_user(user_id: str, body: UserPatch, request: Request, admin: Admin, db: Db) -> dict:
    settings = request.app.state.settings
    sent = body.model_fields_set
    if sent & {"daily_cap_usd", "monthly_cap_usd"} and not is_founding_admin(admin, settings):
        raise HTTPException(403, _FOUNDING_ONLY)
    target = await db.get(User, user_id)
    if target is None:
        raise HTTPException(404, "No such user.")
    if sent & {"is_admin", "disabled"}:
        if is_founding_admin(target, settings):
            raise HTTPException(403, "Founding admins can't be changed here.")
        if target.id == admin.id:
            raise HTTPException(403, "You can't change your own admin access or disable yourself.")
    # Every rule above passed: apply it all.
    if "is_admin" in sent and body.is_admin is not None:
        target.is_admin = body.is_admin
    if "disabled" in sent and body.disabled is not None:
        if body.disabled:
            target.disabled_at = target.disabled_at or datetime.now(UTC)
            await service.end_sessions(db, target.id)
        else:
            target.disabled_at = None
    if "daily_cap_usd" in sent:
        # The same amount is the ceiling an organisation admin can't set this share above.
        target.daily_cap_usd = target.max_share_usd = body.daily_cap_usd
    if "monthly_cap_usd" in sent:
        target.monthly_cap_usd = body.monthly_cap_usd
    await db.flush()
    return await _row(db, target, settings, datetime.now(UTC))


async def _org_row(db, org: Organisation, now: datetime) -> dict:
    people = (
        await db.execute(
            select(OrgMember.role, User.id, User.email, User.disabled_at)
            .join(User, User.id == OrgMember.user_id)
            .where(OrgMember.org_id == org.id)
            .order_by(User.email)
        )
    ).all()
    admins = [p for p in people if p.role == "admin"]
    # Every admin is disabled: nobody can run the organisation until Zerolag names one.
    stuck = not any(p.disabled_at is None for p in admins)
    return {
        "id": org.id,
        "name": org.name,
        "members": len(people),
        "admins": [p.email for p in admins],
        "no_working_admin": stuck,
        # Who can be made admin: listed only while the organisation needs one.
        "enabled_members": [
            {"id": p.id, "email": p.email} for p in people if stuck and p.disabled_at is None
        ],
        "daily_cap_usd": None if org.daily_cap_usd is None else _money(org.daily_cap_usd),
        "monthly_cap_usd": None if org.monthly_cap_usd is None else _money(org.monthly_cap_usd),
        "spent_today": _money(await org_spent_today(db, org.id, now)),
        "spent_this_month": _money(await org_spent_this_month(db, org.id, now)),
    }


async def _org(db, org_id: str, *, lock: bool = False) -> Organisation:
    q = select(Organisation).where(Organisation.id == org_id)
    if lock:
        q = q.with_for_update()
    org = await db.scalar(q.execution_options(populate_existing=True))
    if org is None:
        raise HTTPException(404, _NO_ORG)
    return org


@router.get("/organisations")
async def list_organisations(db: Db) -> dict:
    now = datetime.now(UTC)
    orgs = (
        await db.scalars(select(Organisation).order_by(Organisation.name, Organisation.id))
    ).all()
    # A few lookups per organisation: fine while there are few; group them if it grows.
    return {"organisations": [await _org_row(db, o, now) for o in orgs]}


@router.patch("/organisations/{org_id}")
async def patch_organisation(
    org_id: str, body: OrgPatch, request: Request, admin: Admin, db: Db
) -> dict:
    sent = body.model_fields_set
    if sent and not is_founding_admin(admin, request.app.state.settings):
        raise HTTPException(403, _FOUNDING_ONLY)
    org = await _org(db, org_id, lock=True)
    if "daily_cap_usd" in sent:
        org.daily_cap_usd = body.daily_cap_usd
        # A lowered or cleared total brings shares above the new ceiling down to it.
        await org_service.clamp_shares(db, org, request.app.state.settings.default_daily_cap_usd)
    if "monthly_cap_usd" in sent:
        org.monthly_cap_usd = body.monthly_cap_usd
    await db.flush()
    return await _org_row(db, org, datetime.now(UTC))


@router.post("/organisations/{org_id}/admins")
async def add_organisation_admin(org_id: str, body: OrgAdminIn, db: Db) -> dict:
    """Only for an organisation whose every admin is disabled: name one of its enabled
    members admin. Otherwise the organisation's own admins decide its roles."""
    org = await _org(db, org_id, lock=True)  # the lock keeps two fixes from racing
    now = datetime.now(UTC)
    if not (await _org_row(db, org, now))["no_working_admin"]:
        raise HTTPException(409, _HAS_ADMIN)
    member = await db.scalar(
        select(OrgMember)
        .join(User, User.id == OrgMember.user_id)
        .where(
            OrgMember.org_id == org.id,
            OrgMember.user_id == body.user_id,
            User.disabled_at.is_(None),
        )
    )
    if member is None:
        raise HTTPException(400, _NOT_ENABLED_MEMBER)
    member.role = "admin"
    await db.flush()
    return await _org_row(db, org, now)
