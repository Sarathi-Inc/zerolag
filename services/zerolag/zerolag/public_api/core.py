"""The `/v1` call: one decorator for every route, so nothing is reachable undeclared.

Before a handler runs: the bearer must be a live personal token (`zlp_…`) whose owner isn't
disabled (401, one sentence for every case), within the per-minute limit it shares with `/mcp`
(429 with Retry-After), and holding the call's permission (403 naming it; `"any"` lets every
live token in). After the handler, or on any refusal once the token is known, the call is
recorded in the token's audit log and committed with the handler's writes before the answer
goes out. Refusals are `{"detail": sentence}`; anything unexpected is a 500 sentence that
holds nothing of the error. Every answer has the public security and no-store headers.

A path or method that isn't a declared call is a 404 (`catch_all_router`, included last).
"""

import contextlib
import inspect
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from functools import wraps
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.accounts.models import User
from zerolag.builder.models import Project
from zerolag.outside import audit, permissions, routes, tokens
from zerolag.outside.intake import RETRY_AFTER_S, TOO_FAST_TOKEN
from zerolag.outside.keys import OutsideRefused
from zerolag.outside.models import PersonalToken, TokenRequest
from zerolag.scoped import OwnerScope
from zerolag.sharing.access import AgentAccess, Role

log = logging.getLogger(__name__)

PREFIX = "/v1"
ANY = "any"  # a call every live token may make
NOT_OURS = "That isn't part of Zerolag's API."
FAILED = "Something went wrong. Try again in a minute."
AGENT_NOT_FOUND = "That agent wasn't found."
BAD_REQUEST = "That request isn't valid. Check its parameters."
STATE_PROJECT = "v1_project_id"  # request.state: the agent the call was about, for its event
STATE_DETAIL = "v1_event_detail"  # request.state: the event's detail (who decided an approval)

router = APIRouter(prefix=PREFIX, include_in_schema=True, tags=["v1"])
catch_all_router = APIRouter(include_in_schema=False)


@dataclass(frozen=True)
class Call:
    name: str
    permission: str | tuple[str, ...]  # a tuple: any one of them will do
    # the body's fields, each with a short description (type, limits, optional); None: no body
    body: dict[str, str] | None = None


CALLS: dict[tuple[str, str], Call] = {}


class Requested(Exception):
    """Raised by a handler whose call became a confirmation request (`requests.create` on the
    call's own session): `_run` commits it with the event (outcome `requested`) and answers
    202 `{"request": …}`, with `extra`'s fields beside it (such as a `link`)."""

    def __init__(self, request: TokenRequest, extra: dict[str, Any] | None = None) -> None:
        super().__init__(request.id)
        self.request = request
        self.extra = dict(extra or {})


@dataclass(frozen=True)
class Ctx:
    request: Request
    db: AsyncSession  # the call's own session; the decorator commits it
    token: PersonalToken
    owner: User


def permission_sentence(permission: str | tuple[str, ...]) -> str:
    named = permission if isinstance(permission, str) else " or ".join(permission)
    return f"This token needs the {named} permission for that."


def allowed(token: PersonalToken, permission: str | tuple[str, ...]) -> bool:
    """Whether `token` may make a call needing `permission` ("any", one, or any one of a
    tuple)."""
    if isinstance(permission, tuple):
        return any(permissions.has(token, p) for p in permission)
    return permission == ANY or permissions.has(token, permission)


def request_for(app: Any) -> Request:
    """A request with no HTTP behind it, for a `Ctx` built outside a `/v1` call (`/mcp`'s read
    tools): the Studio functions a view calls read only `request.app` and `request.state`; it
    carries no headers and no query."""
    return Request({"type": "http", "method": "GET", "path": PREFIX, "headers": [], "app": app})


Need = Literal["use", "edit", "owner"]
_RANK = {"use": 1, "edit": 2, "owner": 3}
_ROLE: dict[str, Role] = {"owner": "owner", "edit": "editor", "use": "user"}
LEVEL_TOO_LOW = "Your access to that agent doesn't allow this."


async def agent(ctx: Ctx, project_id: str, need: Need) -> AgentAccess:
    """Agent `project_id` as the token's person reaches it: their own, or one shared with them,
    if the token reaches it. Anything else (another person's agent not shared with them, one
    out of reach, an unknown id) is the same 404. The call needs both the token's permission
    (checked before) and the person's level, never more: `need` "use" (seeing it), "edit"
    (its workspace: building, plans, tests, feedback, improvements, previews) or "owner"
    (deploying, autonomy, Can ask, outside access, its real runs); too low a level is 403.
    Marks the call's audit event with the agent. The access carries the token: what it does
    is recorded as "token" and its spend counts toward the token's cap (on the person's own
    account, as a co-editor's does)."""
    project = await ctx.db.scalar(
        select(Project).where(Project.id == project_id, Project.kind == "agent")
    )
    level = None if project is None else await tokens.level(ctx.db, ctx.token, project.id)
    if project is None or level is None:
        raise OutsideRefused(404, AGENT_NOT_FOUND)
    setattr(ctx.request.state, STATE_PROJECT, project.id)
    if _RANK[level] < _RANK[need]:
        raise OutsideRefused(403, LEVEL_TOO_LOW)
    return await _access(ctx.db, ctx.owner, project, level, ctx.token.id)


async def _access(
    db: AsyncSession, person: User, project: Project, level: str, token_id: str | None
) -> AgentAccess:
    """The person's access at `level`: the owner's own, or (shared) the owner's scope for the
    agent's data with the person acting."""
    if level == "owner":
        scope = OwnerScope(db, person.id)
        return AgentAccess(scope, project, person, "owner", person, personal_token_id=token_id)
    owner = await db.get(User, project.owner_id)
    if owner is None or owner.disabled_at is not None:
        raise OutsideRefused(404, AGENT_NOT_FOUND)
    scope = OwnerScope(db, owner.id)
    role = _ROLE[level]
    return AgentAccess(scope, project, person, role, owner, personal_token_id=token_id)


async def person_access(
    db: AsyncSession, person: User, project: Project, need: Need
) -> AgentAccess:
    """The access of the person answering a token's request, decided again now (a share may
    have gone since it was asked): their own agent, or one shared with them at `need` or above.
    Refuses (404) otherwise. What the approval does is the person's own (no token)."""
    from zerolag.orgs.access import share_level  # lazy: orgs imports more of the app

    level = await share_level(db, person, "agent", project.owner_id, project.id)
    if level is None or _RANK[level] < _RANK[need]:
        raise OutsideRefused(404, AGENT_NOT_FOUND)
    return await _access(db, person, project, level, None)


def _answer(result: Any) -> Response:
    if isinstance(result, Response):
        result.headers.update(routes._headers())
        return result
    return JSONResponse(jsonable_encoder(result), headers=routes._headers())


async def _record(
    app: Any, request: Request, token: PersonalToken, name: str, outcome: str, status: int
) -> None:
    """The call's event in its own session (a refusal before the call had one)."""
    async with app.state.sessionmaker() as db:
        project_id = getattr(request.state, STATE_PROJECT, None)
        await audit.record(db, token, name, outcome, status, project_id)
        await db.commit()


async def _run(
    request: Request,
    key: tuple[str, str],
    handler: Callable[..., Awaitable[Any]],
    params: dict[str, Any],
) -> Response:
    app = request.app
    try:
        token = await tokens.authenticate_and_commit(app, routes._bearer(request))
    except OutsideRefused as exc:
        return routes._refused(exc)  # no token: nothing to record against
    call = CALLS[key]  # read each time: the registry is the source of truth
    async with app.state.sessionmaker() as db:
        owner = await db.get(User, token.owner_id)
        if owner is None or owner.disabled_at is not None:
            refusal: OutsideRefused | None = OutsideRefused(401, tokens.BAD_TOKEN)
        elif not routes._rate_ok(app, token.id):  # one count with /mcp's
            refusal = OutsideRefused(429, TOO_FAST_TOKEN, RETRY_AFTER_S)
        elif not allowed(token, call.permission):
            refusal = OutsideRefused(403, permission_sentence(call.permission))
        else:
            refusal = None
        if refusal is not None:
            await audit.record(db, token, call.name, "refused", refusal.status)
            await db.commit()
            return routes._refused(refusal)
        ctx = Ctx(request=request, db=db, token=token, owner=owner)
        outcome = "done"
        try:
            answer = _answer(await handler(ctx, **params))
        except Requested as asked:
            from zerolag.public_api import requests  # import cycle

            setattr(request.state, STATE_PROJECT, asked.request.project_id)
            body = {"request": await requests.view(db, asked.request), **asked.extra}
            answer = JSONResponse(
                jsonable_encoder(body), status_code=202, headers=routes._headers()
            )
            outcome = "requested"
        except (OutsideRefused, HTTPException) as exc:
            await db.rollback()
            if isinstance(exc, HTTPException):
                sentence = exc.detail if isinstance(exc.detail, str) else FAILED
                exc = OutsideRefused(exc.status_code, sentence)
            await _record(app, request, token, call.name, "refused", exc.status)
            return routes._refused(exc)
        except Exception:
            log.exception("/v1 call %s failed", call.name)
            await db.rollback()
            await _record(app, request, token, call.name, "failed", 500)
            return routes._error(500, FAILED)
        project_id = getattr(request.state, STATE_PROJECT, None)
        detail = getattr(request.state, STATE_DETAIL, None)
        try:
            await audit.record(
                db, token, call.name, outcome, answer.status_code, project_id, detail
            )
            await db.commit()  # the handler's writes and the event, before the answer
        except Exception:
            # no event, no answer: the call failed as a whole (its writes rolled back)
            log.exception("/v1 call %s could not be recorded", call.name)
            with contextlib.suppress(Exception):
                await db.rollback()
            return routes._error(500, FAILED)
        return answer


def call(
    method: str,
    path: str,
    name: str,
    permission: str | tuple[str, ...],
    body: dict[str, str] | None = None,
):
    """Declares `method path` (the full path, `/v1/…`) as the call `name`, needing
    `permission` (one of `permissions.PERMISSIONS`, a tuple of them where any one will do, or
    "any"). `body` names the fields the handler reads from its body, each with a short
    description for the public reference (a test keeps it to what the handler reads). The
    handler takes `ctx: Ctx` first; its other parameters are FastAPI's (path and query), as on
    any route."""
    if not path.startswith(PREFIX + "/"):
        raise ValueError(f"a /v1 call's path starts with {PREFIX}/: {path!r}")
    given = permission if isinstance(permission, tuple) else (permission,)
    if permission != ANY and (not given or any(p not in permissions.PERMISSIONS for p in given)):
        raise ValueError(f"unknown permission {permission!r}")
    key = (method.upper(), path)
    if key in CALLS:
        raise ValueError(f"{key} is declared twice")

    def register(handler: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
        sig = inspect.signature(handler, eval_str=True)
        rest = [
            p.replace(kind=inspect.Parameter.KEYWORD_ONLY)
            for p in list(sig.parameters.values())[1:]  # past ctx
        ]
        request_param = inspect.Parameter(
            "_v1_request", inspect.Parameter.KEYWORD_ONLY, annotation=Request
        )

        @wraps(handler)
        async def endpoint(_v1_request: Request, **params: Any) -> Response:
            return await _run(_v1_request, key, handler, params)

        endpoint.__signature__ = sig.replace(  # type: ignore[attr-defined]
            parameters=[request_param, *rest], return_annotation=Response
        )
        CALLS[key] = Call(name=name, permission=permission, body=body)
        router.add_api_route(
            path[len(PREFIX) :],
            endpoint,
            methods=[key[0]],
            name=name,
            response_model=None,
        )
        return handler

    return register


async def on_invalid(request: Request, exc: RequestValidationError) -> Response:
    """A `/v1` call whose path or query doesn't parse: a sentence, never FastAPI's error list.
    Other routes keep FastAPI's answer."""
    path = request.url.path
    if path != PREFIX and not path.startswith(PREFIX + "/"):
        return await request_validation_exception_handler(request, exc)
    return routes._error(422, BAD_REQUEST)


@catch_all_router.api_route(
    PREFIX + "/{path:path}",
    methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
)
@catch_all_router.api_route(
    PREFIX, methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]
)
async def not_ours(path: str = "") -> Response:
    """Anything under `/v1` that isn't a declared call. No token check and no event: it names
    no call, and the same 404 for everyone tells a caller nothing."""
    return routes._error(404, NOT_OURS)
