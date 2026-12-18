"""/api/token-requests: the owner lists the confirmation requests their personal tokens made
and answers them. Signed in only: a bearer of any kind (a personal token included) is
refused, so a token can never answer a request. Another owner's request is "not found"."""

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select

from zerolag.accounts.deps import Db, current_user
from zerolag.accounts.models import User
from zerolag.http import require_json
from zerolag.outside.keys import OutsideRefused
from zerolag.outside.models import PersonalToken, TokenRequest
from zerolag.public_api import requests

SESSION_ONLY = "Answer requests in Zerolag, signed in."
NOT_A_CONNECTION_REQUEST = "Only a request to connect an app takes a connection."
LIMIT = 100


async def signed_in_only(request: Request) -> None:
    """No bearer and no key: only the owner's own session answers requests."""
    auth = request.headers.get("authorization", "").strip()
    if request.headers.get("x-api-key") is not None or auth:
        raise HTTPException(status_code=403, detail=SESSION_ONLY)


OPEN = ("pending", "approving")
CONNECTION_FIELDS = ("app", "kind", "label", "address")

router = APIRouter(
    prefix="/api/token-requests",
    tags=["outside"],
    dependencies=[Depends(signed_in_only), Depends(require_json)],
)
Owner = Annotated[User, Depends(current_user)]


class Decision(BaseModel):
    approve: bool
    # a connection request: the owner's connection that completes it
    connection_id: str | None = Field(default=None, max_length=100)


@router.get("")
async def list_requests(
    db: Db, owner: Owner, status: Literal["pending", "open", "all"] = "pending"
) -> dict[str, Any]:
    """Newest first: the pending ones, or the latest 100 of any status. Each shows its
    token's name, whether it is out of date, and the fields it changes (when its kind says)."""
    await requests.expire(db, owner_id=owner.id)
    stmt = select(TokenRequest).where(TokenRequest.owner_id == owner.id)
    if status == "pending":
        stmt = stmt.where(TokenRequest.status == "pending")
    elif status == "open":  # still waiting or being approved: what the Studio polls
        stmt = stmt.where(TokenRequest.status.in_(("pending", "approving")))
    rows = list(
        await db.scalars(
            stmt.order_by(TokenRequest.created_at.desc(), TokenRequest.id.desc()).limit(LIMIT)
        )
    )
    return {"requests": await _owner_views(db, rows)}


@router.get("/{request_id}")
async def get_request(request_id: str, db: Db, owner: Owner) -> dict[str, Any]:
    """One request, any status, as the list shows it: the Connections page opens a connection
    request with it. Another owner's is "not found"."""
    await requests.expire(db, owner_id=owner.id)
    row = await db.scalar(
        select(TokenRequest).where(TokenRequest.id == request_id, TokenRequest.owner_id == owner.id)
    )
    if row is None:
        raise HTTPException(status_code=404, detail=requests.NOT_FOUND)
    (view,) = await _owner_views(db, [row])
    return view


def _connection(r: TokenRequest) -> dict[str, str] | None:
    """What a connection request asks to connect: `{app}` for the catalogue, or `{kind, label,
    address}` for the owner's own. Only those fields (a token can never send a key)."""
    if r.call != requests.CONNECTION_CALL:
        return None
    payload = r.payload_json or {}
    return {k: payload[k] for k in CONNECTION_FIELDS if isinstance(payload.get(k), str)}


def _use_token(r: TokenRequest) -> dict[str, Any] | None:
    """A use-token request's terms, for the owner to read before answering: `{name,
    daily_cap_usd, expires_in_days, approve}`, only those fields and only well-typed values
    (the name is the AI tool's own text)."""
    if r.call != requests.USE_TOKEN_CALL:
        return None
    payload = r.payload_json or {}
    name, cap = payload.get("name"), payload.get("daily_cap_usd")
    days, approve = payload.get("expires_in_days"), payload.get("approve")
    return {
        "name": name if isinstance(name, str) else None,
        "daily_cap_usd": cap if isinstance(cap, str) else None,
        "expires_in_days": days if type(days) is int else None,
        "approve": approve is True,
    }


async def _owner_views(db: Db, rows: list[TokenRequest]) -> list[dict[str, Any]]:
    names = await requests.names(db, rows)
    token_ids = {r.token_id for r in rows if r.token_id}
    tokens: dict[str, str] = {}
    if token_ids:
        found = await db.execute(
            select(PersonalToken.id, PersonalToken.name).where(PersonalToken.id.in_(token_ids))
        )
        tokens = dict(found.all())
    out = []
    for r in rows:
        pending = r.status == "pending"
        out.append(
            {
                **requests.request_view(r, names.get(r.project_id)),
                "token": tokens.get(r.token_id) if r.token_id else None,
                "stale": r.status == "stale" or (pending and await requests.is_stale(db, r)),
                # only requests still open get the checks: decided rows are history
                "changes": await requests.changes(db, r) if r.status in OPEN else None,
                "connection": _connection(r),
                "use_token": _use_token(r),
            }
        )
    return out


@router.post("/{request_id}/decision")
async def decide(
    request_id: str, body: Decision, request: Request, db: Db, owner: Owner
) -> dict[str, Any]:
    if body.connection_id is not None:
        call = await db.scalar(
            select(TokenRequest.call).where(
                TokenRequest.id == request_id, TokenRequest.owner_id == owner.id
            )
        )
        if call is not None and call != requests.CONNECTION_CALL:
            raise HTTPException(status_code=422, detail=NOT_A_CONNECTION_REQUEST)
    try:
        answer = {} if body.connection_id is None else {"connection_id": body.connection_id}
        r = await requests.decide(request.app, owner, request_id, body.approve, answer)
    except OutsideRefused as e:
        raise HTTPException(status_code=e.status, detail=e.sentence) from None
    return await requests.view(db, r)
