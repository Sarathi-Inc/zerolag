"""/api/personal-tokens: the owner lists, makes and revokes personal tokens. Session only;
another owner's token is "not found". A token's plaintext is in the create response only."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import aliased

from zerolag.accounts.deps import Db, current_user
from zerolag.accounts.models import User
from zerolag.assistant.routes import session_only
from zerolag.builder.models import Project
from zerolag.employees.names import join_shown_name, shown_name
from zerolag.http import require_json
from zerolag.outside import permissions, tokens
from zerolag.outside.keys import OutsideRefused
from zerolag.outside.models import PersonalToken, TokenEvent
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
EVENTS_PAGE = 50
BAD_CURSOR = "That cursor isn't valid; use next_cursor from the last page."
NOT_FOUND = "That token wasn't found."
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


def _token(t: PersonalToken, requested_by: str | None = None) -> dict[str, Any]:
    """A token's row; `requested_by` names the token that asked for a use token."""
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
        "requested_by": requested_by,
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
    """The live tokens, oldest first. A use token names the token that asked for it, even
    when that one was revoked since."""
    asker = aliased(PersonalToken)
    rows = await db.execute(
        select(PersonalToken, asker.name)
        .outerjoin(asker, asker.id == PersonalToken.requested_by_id)
        .where(PersonalToken.owner_id == owner.id, PersonalToken.revoked_at.is_(None))
        .order_by(PersonalToken.created_at, PersonalToken.id)
    )
    base = request.app.state.settings.public_base_url.rstrip("/")
    return {"tokens": [_token(t, by) for t, by in rows.all()], "base_url": base}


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


@router.get("/{token_id}/events")
async def token_events(
    token_id: str, db: Db, owner: Owner, cursor: str | None = None
) -> dict[str, Any]:
    """The token's calls, newest first, 50 a page; `cursor` is the last event id of the page
    before."""
    token = await db.get(PersonalToken, token_id)
    if token is None or token.owner_id != owner.id:
        raise HTTPException(status_code=404, detail=NOT_FOUND)
    query = select(TokenEvent).where(TokenEvent.token_id == token.id)
    if cursor:
        after = await db.scalar(
            select(TokenEvent.created_at).where(
                TokenEvent.id == cursor, TokenEvent.token_id == token.id
            )
        )
        if after is None:
            raise HTTPException(status_code=400, detail=BAD_CURSOR)
        query = query.where(
            (TokenEvent.created_at < after)
            | ((TokenEvent.created_at == after) & (TokenEvent.id < cursor))
        )
    rows = list(
        await db.scalars(
            query.order_by(TokenEvent.created_at.desc(), TokenEvent.id.desc()).limit(
                EVENTS_PAGE + 1
            )
        )
    )
    page = rows[:EVENTS_PAGE]
    ids = {e.project_id for e in page if e.project_id}
    names: dict[str, str] = {}
    if ids:
        found = await db.execute(
            join_shown_name(select(Project.id, shown_name()).select_from(Project)).where(
                Project.id.in_(ids)
            )
        )
        names = {project_id: name for project_id, name in found.all() if name}
    return {
        "events": [
            {
                "call": e.call,
                "agent": names.get(e.project_id) if e.project_id else None,
                "outcome": e.outcome,
                "detail": e.detail,  # who decided, for an approval answered in the token's app
                "at": _iso(e.created_at),
            }
            for e in page
        ],
        "next_cursor": page[-1].id if len(rows) > EVENTS_PAGE else None,
    }
