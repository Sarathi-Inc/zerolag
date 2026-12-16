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
from zerolag.proxy.limits import effective_cap, monthly_cap, spent_this_month, spent_today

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
        raise HTTPException(403, "Only founding admins can change spending limits.")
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
        target.daily_cap_usd = body.daily_cap_usd
    if "monthly_cap_usd" in sent:
        target.monthly_cap_usd = body.monthly_cap_usd
    await db.flush()
    return await _row(db, target, settings, datetime.now(UTC))
