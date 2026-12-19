"""`/v1` calls a token makes about its own confirmation requests: list them and read one.
Any live token may; it sees only its own. Answering one is the owner's, in Zerolag: no `/v1`
call decides a request. Reading one that holds a secret (a use token) shows it this once."""

from typing import Any

from sqlalchemy import select

from zerolag.outside.keys import OutsideRefused
from zerolag.outside.models import TokenRequest
from zerolag.public_api import requests
from zerolag.public_api.core import ANY, STATE_PROJECT, Ctx, call

PAGE = 50


@call("GET", "/v1/requests", "list_requests", ANY)
async def list_requests(ctx: Ctx) -> dict[str, Any]:
    """This token's latest confirmation requests, newest first."""
    return await list_requests_view(ctx)


async def list_requests_view(ctx: Ctx) -> dict[str, Any]:
    """This token's requests, newest first, the latest 50."""
    await requests.expire(ctx.db, token_id=ctx.token.id)
    rows = list(
        await ctx.db.scalars(
            select(TokenRequest)
            .where(TokenRequest.token_id == ctx.token.id)
            .order_by(TokenRequest.created_at.desc(), TokenRequest.id.desc())
            .limit(PAGE)
        )
    )
    names = await requests.names(ctx.db, rows)
    return {"requests": [requests.request_view(r, names.get(r.project_id)) for r in rows]}


@call("GET", "/v1/requests/{request_id}", "get_request", ANY)
async def get_request(ctx: Ctx, request_id: str) -> dict[str, Any]:
    """One confirmation request and the owner's answer."""
    return await get_request_view(ctx, request_id)


async def get_request_view(ctx: Ctx, request_id: str) -> dict[str, Any]:
    await requests.expire(ctx.db, token_id=ctx.token.id)
    r = await ctx.db.get(TokenRequest, request_id)
    if r is None or r.token_id != ctx.token.id:
        raise OutsideRefused(404, requests.NOT_FOUND)
    await ctx.db.refresh(r)  # after the expiry update
    setattr(ctx.request.state, STATE_PROJECT, r.project_id)
    secret = await requests.take_secret(ctx.db, r, ctx.request.app.state.settings)
    shown = await requests.view(ctx.db, r)
    if secret is not None:  # shown this once: the call's commit records that before it answers
        shown["result"] = secret
    return shown
