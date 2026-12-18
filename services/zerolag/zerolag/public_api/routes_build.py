"""`/v1` calls that build: start an agent from a message, send the builder a message, and read
a turn back. The builder runs in the background (`builder.turns`); the caller polls `get_turn`.
Needs `build`. A token reaches the agents it starts."""

from typing import Any

from fastapi import Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse

from zerolag.builder import turns
from zerolag.builder.models import BuilderTurn, Project
from zerolag.builder.routes import UNTITLED, _title_of
from zerolag.outside import tokens
from zerolag.outside.keys import OutsideRefused
from zerolag.outside.routes import _headers
from zerolag.public_api.core import STATE_PROJECT, Ctx, agent, call

BAD_MESSAGE = "The message must be text of 1 to 8,000 characters."
TURN_NOT_FOUND = "That turn wasn't found."
MAX_MESSAGE = 8_000


async def _message(request: Request) -> str:
    """The body's `message`: text of 1 to 8,000 characters."""
    try:
        body = await request.json()
    except ValueError:
        raise OutsideRefused(422, BAD_MESSAGE) from None
    text = body.get("message") if isinstance(body, dict) else None
    return _valid(text)


def _valid(text: Any) -> str:
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_MESSAGE:
        raise OutsideRefused(422, BAD_MESSAGE)
    return text


def _accepted(body: dict[str, Any]) -> JSONResponse:
    return JSONResponse(jsonable_encoder(body), status_code=202, headers=_headers())


def _idempotency(request: Request) -> str | None:
    key = request.headers.get("idempotency-key", "").strip()
    return key[:200] or None


@call("POST", "/v1/agents", "start_agent", "build")
async def start_agent(ctx: Ctx) -> Any:
    return _accepted(await start_agent_view(ctx, await _message(ctx.request)))


async def start_agent_view(ctx: Ctx, message: str) -> dict[str, Any]:
    message = _valid(message)
    # (No idempotency key here: a retry would start a second agent.)
    # The Studio's `create_project`: the message is the prompt, and its start the title.
    project = Project(
        owner_id=ctx.owner.id,
        title=_title_of(message) or UNTITLED,
        prompt=message,
        status="conversing",
    )
    ctx.db.add(project)
    await ctx.db.flush()
    await tokens.add_agent(ctx.db, ctx.token.id, project.id)
    turn = await turns.start(ctx.request.app, ctx.db, project, message, ctx.token, None)
    setattr(ctx.request.state, STATE_PROJECT, project.id)
    return {"agent": {"id": project.id}, "turn": await turns.view(ctx.db, turn)}


@call("POST", "/v1/agents/{project_id}/messages", "send_builder_message", "build")
async def send_builder_message(ctx: Ctx, project_id: str) -> Any:
    message = await _message(ctx.request)
    return _accepted(
        await send_builder_message_view(ctx, project_id, message, _idempotency(ctx.request))
    )


async def send_builder_message_view(
    ctx: Ctx, project_id: str, message: str, idem: str | None = None
) -> dict[str, Any]:
    message = _valid(message)
    access = await agent(ctx, project_id)
    turn = await turns.start(ctx.request.app, ctx.db, access.project, message, ctx.token, idem)
    return await turns.view(ctx.db, turn)


@call("GET", "/v1/agents/{project_id}/turns/{turn}", "get_turn", "build")
async def get_turn(ctx: Ctx, project_id: str, turn: str) -> dict[str, Any]:
    return await get_turn_view(ctx, project_id, turn)


async def get_turn_view(ctx: Ctx, project_id: str, turn_id: str) -> dict[str, Any]:
    access = await agent(ctx, project_id)
    turn = await ctx.db.get(BuilderTurn, turn_id)
    if turn is None or turn.project_id != access.project.id or turn.token_id != ctx.token.id:
        raise OutsideRefused(404, TURN_NOT_FOUND)
    return await turns.view(ctx.db, turn)
