import re
from functools import cache
from typing import Annotated
from zoneinfo import available_timezones

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select

from zerolag.accounts import service
from zerolag.accounts.admin import disabled_sentence, is_admin, is_founding_admin
from zerolag.accounts.deps import COOKIE, Db, current_user
from zerolag.accounts.models import User
from zerolag.http import require_json
from zerolag.memory import store
from zerolag.orgs import service as orgs
from zerolag.orgs.models import Organisation, OrgMember
from zerolag.proxy.limits import monthly_cap

router = APIRouter(prefix="/api/auth")

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s.]+(\.[^@\s.]+)+$")


def valid_email(v: str) -> str:
    """The normalised address, or ValueError (a 422 in a request body). Sign-up and
    organisation invites check addresses the same way."""
    v = service.normalize_email(v)
    if len(v) > 254 or not _EMAIL_RE.match(v):
        raise ValueError("invalid email address")
    return v


class Credentials(BaseModel):
    email: str
    password: str = Field(min_length=10, max_length=128)

    @field_validator("email")
    @classmethod
    def _email(cls, v: str) -> str:
        return valid_email(v)


def _set_cookie(request: Request, response: Response, token: str) -> None:
    settings = request.app.state.settings
    response.set_cookie(
        COOKIE,
        token,
        max_age=settings.session_days * 86400,
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
        path="/",
    )


@router.post("/signup", status_code=201, dependencies=[Depends(require_json)])
async def signup(body: Credentials, request: Request, response: Response, db: Db) -> dict:
    settings = request.app.state.settings
    try:
        user = await service.signup(db, settings, body.email, body.password)
    except service.InviteOnly:
        raise HTTPException(403, "Sign-up is by invitation only.") from None
    except service.EmailTaken:
        raise HTTPException(409, "An account with this email already exists") from None
    token = await service.create_session(db, settings, user)
    _set_cookie(request, response, token)
    return {"id": user.id, "email": user.email}


@router.post("/login", dependencies=[Depends(require_json)])
async def login(body: Credentials, request: Request, response: Response, db: Db) -> dict:
    settings = request.app.state.settings
    try:
        token = await service.login(db, settings, body.email, body.password)
    except service.BadCredentials:
        raise HTTPException(401, "Email or password is incorrect") from None
    except service.TooManyAttempts:
        raise HTTPException(429, "Too many attempts. Try again in a few minutes.") from None
    except service.AccountDisabled:
        raise HTTPException(403, disabled_sentence(settings)) from None
    user = await service.user_for_token(db, token)
    _set_cookie(request, response, token)
    return {"id": user.id, "email": user.email}


@router.post("/logout", status_code=204)
async def logout(
    request: Request,
    db: Db,
    _user: Annotated[User, Depends(current_user)],  # auth first (R9), then the CSRF guard
    _json: Annotated[None, Depends(require_json)],
) -> Response:
    await service.logout(db, request.cookies[COOKIE])
    response = Response(status_code=204)
    response.delete_cookie(COOKIE, path="/", httponly=True, samesite="lax")
    return response


async def _me(request: Request, db: Db, user: User) -> dict:
    cap = user.daily_cap_usd
    if cap is None:
        cap = request.app.state.settings.default_daily_cap_usd
    settings = request.app.state.settings
    monthly = monthly_cap(user, settings)
    mine = await db.scalar(select(OrgMember).where(OrgMember.user_id == user.id))
    organisation = None
    if mine is not None:
        organisation = {
            "id": mine.org_id,
            "name": (await db.get(Organisation, mine.org_id)).name,
            "role": mine.role,
        }
    pending = []
    for inv in await orgs.pending_invites_for(db, user):
        org = await db.get(Organisation, inv.org_id)
        by = await db.get(User, inv.invited_by) if inv.invited_by else None
        pending.append(
            {
                "id": inv.id,
                "organisation_name": org.name,
                "invited_by_email": by.email if by else None,
                "role": inv.role,
                "expires_at": inv.expires_at.isoformat(),
            }
        )
    return {
        "id": user.id,
        "email": user.email,
        "is_admin": is_admin(user, settings),
        "is_founding_admin": is_founding_admin(user, settings),
        "daily_cap_usd": f"{cap:.2f}",
        "monthly_cap_usd": None if monthly is None else f"{monthly:.2f}",
        "timezone": user.timezone,
        "memory_enabled": user.memory_enabled,
        "memory_sensitive": user.memory_sensitive,
        # where outside code reaches the model gateway (Settings shows it and its snippets)
        "gateway_url": f"{settings.public_base_url.rstrip('/')}/gateway",
        "organisation": organisation,
        "pending_invites": pending,
    }


@router.get("/me")
async def me(request: Request, db: Db, user: Annotated[User, Depends(current_user)]) -> dict:
    return await _me(request, db, user)


@cache
def _zones() -> frozenset[str]:
    return frozenset(available_timezones())


class MeChange(BaseModel):
    timezone: str | None = Field(default=None, max_length=64)
    memory_enabled: bool | None = None
    memory_sensitive: bool | None = None

    @field_validator("timezone")
    @classmethod
    def _zone(cls, v: str | None) -> str | None:
        if v is not None and v not in _zones():
            raise ValueError("an unknown time zone")
        return v


@router.patch("/me", dependencies=[Depends(require_json)])
async def change_me(
    request: Request, db: Db, user: Annotated[User, Depends(current_user)], body: MeChange
) -> dict:
    """The account-wide time zone (IANA), used for AI employees' schedules, and the Memory
    settings. A session cookie is the only way in: model and API tokens never reach the
    account routes."""
    if body.timezone is not None:
        user.timezone = body.timezone
    if body.memory_sensitive is not None:
        user.memory_sensitive = body.memory_sensitive
    if body.memory_enabled is not None and body.memory_enabled != user.memory_enabled:
        await store.set_enabled(db, user.id, body.memory_enabled)
    out = await _me(request, db, user)
    await db.commit()
    return out
