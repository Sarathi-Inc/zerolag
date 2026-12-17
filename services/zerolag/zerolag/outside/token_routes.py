"""/api/personal-tokens: the owner lists, makes and revokes personal tokens. Session only;
another owner's token is "not found". A token's plaintext is in the create response only."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import select

from zerolag.accounts.deps import Db, current_user
from zerolag.accounts.models import User
from zerolag.assistant.routes import session_only
from zerolag.http import require_json
from zerolag.outside import permissions, tokens
from zerolag.outside.keys import OutsideRefused
from zerolag.outside.models import PersonalToken
from zerolag.proxy.limits import effective_cap

router = APIRouter(
    prefix="/api/personal-tokens",
    tags=["outside"],
    dependencies=[Depends(session_only), Depends(require_json)],
)
Owner = Annotated[User, Depends(current_user)]
EXPIRY_DAYS = (30, 90)
DEFAULT_DAYS = 90
DEFAULT_CAP = Decimal("10.00")
ONE_EXPIRY = "Choose 30 days, 90 days or a date for the token to expire."


class TokenBody(BaseModel):
    name: str
    permissions: list[str]
    all_agents: bool = False
    project_ids: list[str] = []
    daily_cap_usd: Decimal | None = None
    confirm_risky: bool = True
    expires_in_days: int | None = None
    expires_at: datetime | None = None


def _iso(dt: datetime | None) -> str | None:
    return None if dt is None else dt.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _token(t: PersonalToken) -> dict[str, Any]:
    return {
        "id": t.id,
        "name": t.name,
        "permissions": list(t.permissions or []),
        "all_agents": t.all_agents,
        "project_ids": list(t.project_ids or []),
        "daily_cap_usd": str(t.daily_cap_usd),
        "confirm_risky": t.confirm_risky,
        "created_at": _iso(t.created_at),
        "expires_at": _iso(t.expires_at),
        "last_used_at": _iso(t.last_used_at),
    }


def _expiry(body: TokenBody) -> datetime:
    if body.expires_at is not None and body.expires_in_days is not None:
        raise HTTPException(status_code=422, detail=ONE_EXPIRY)
    if body.expires_at is not None:
        return body.expires_at
    days = DEFAULT_DAYS if body.expires_in_days is None else body.expires_in_days
    if days not in EXPIRY_DAYS:
        raise HTTPException(status_code=422, detail=ONE_EXPIRY)
    return datetime.now(UTC) + timedelta(days=days)


@router.get("")
async def list_tokens(request: Request, db: Db, owner: Owner) -> dict[str, Any]:
    rows = await db.scalars(
        select(PersonalToken)
        .where(PersonalToken.owner_id == owner.id, PersonalToken.revoked_at.is_(None))
        .order_by(PersonalToken.created_at, PersonalToken.id)
    )
    base = request.app.state.settings.public_base_url.rstrip("/")
    return {"tokens": [_token(t) for t in rows], "base_url": base}


@router.post("", status_code=201)
async def create_token(body: TokenBody, request: Request, db: Db, owner: Owner) -> dict[str, Any]:
    try:
        if not set(body.permissions) <= permissions.OFFERED:
            raise OutsideRefused(422, permissions.BAD_PERMISSIONS)
        cap = body.daily_cap_usd
        if cap is None:
            cap = min(DEFAULT_CAP, effective_cap(owner, request.app.state.settings))
        token, plaintext = await tokens.create(
            db,
            owner.id,
            name=body.name,
            permissions=body.permissions,
            all_agents=body.all_agents,
            project_ids=body.project_ids,
            daily_cap_usd=cap,
            confirm_risky=body.confirm_risky,
            expires_at=_expiry(body),
            settings=request.app.state.settings,
        )
    except OutsideRefused as e:
        raise HTTPException(status_code=e.status, detail=e.sentence) from None
    return {"token": _token(token), "plaintext": plaintext}


@router.delete("/{token_id}", status_code=204)
async def revoke_token(token_id: str, request: Request, db: Db, owner: Owner) -> None:
    try:
        await tokens.revoke(db, request.app.state.settings, owner.id, token_id)
    except OutsideRefused as e:
        raise HTTPException(status_code=e.status, detail=e.sentence) from None
