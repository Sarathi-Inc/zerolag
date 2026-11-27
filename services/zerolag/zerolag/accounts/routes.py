import re
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field, field_validator

from zerolag.accounts import service
from zerolag.accounts.deps import COOKIE, Db, current_user
from zerolag.accounts.models import User
from zerolag.http import require_json

router = APIRouter(prefix="/api/auth")

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s.]+(\.[^@\s.]+)+$")


class Credentials(BaseModel):
    email: str
    password: str = Field(min_length=10, max_length=128)

    @field_validator("email")
    @classmethod
    def _email(cls, v: str) -> str:
        v = service.normalize_email(v)
        if len(v) > 254 or not _EMAIL_RE.match(v):
            raise ValueError("invalid email address")
        return v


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
    try:
        user = await service.signup(db, body.email, body.password)
    except service.EmailTaken:
        raise HTTPException(409, "An account with this email already exists") from None
    token = await service.create_session(db, request.app.state.settings, user)
    # Committed before replying: the request's own commit runs after the response
    # is sent, so a call made straight after sign-up could otherwise get a 401.
    await db.commit()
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
    user = await service.user_for_token(db, token)
    await db.commit()  # before replying, as in signup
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


@router.get("/me")
async def me(request: Request, user: Annotated[User, Depends(current_user)]) -> dict:
    cap = user.daily_cap_usd
    if cap is None:
        cap = request.app.state.settings.default_daily_cap_usd
    return {"id": user.id, "email": user.email, "daily_cap_usd": f"{cap:.2f}"}
