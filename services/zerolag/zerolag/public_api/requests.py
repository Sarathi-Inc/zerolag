"""Confirmation requests: a personal token's call that would change what is live becomes a
`TokenRequest` the signed-in owner answers in Zerolag (never a token: no `/v1` or `/mcp` path
decides one).

Each kind of request (`call`) registers an executor, which does the change as the owner, an
`is_stale` check (the agent moved on since the request was made), and optionally `changes`
(the field names the owner's list shows). All three take the request's arguments: its
`payload_json` with its `pin_json` keys added (`plan`, `version` or `improvement`).

A pending request expires after 7 days; that is checked whenever one is read or decided.
"""

import logging
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import FastAPI, HTTPException
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.accounts.models import User
from zerolag.builder.models import Project
from zerolag.employees.names import join_shown_name, shown_name
from zerolag.outside.keys import OutsideRefused
from zerolag.outside.models import PersonalToken, TokenRequest

log = logging.getLogger(__name__)

OUT_OF_DATE = "This agent has changed since the request was made. Decline it and ask again."
NOT_FOUND = "That request wasn't found."
FAILED = "Something went wrong. Try again in a minute."
EXPIRES_AFTER = timedelta(days=7)
SUMMARY_MAX = 200

Executor = Callable[[FastAPI, User, Project, dict], Awaitable[dict]]
StaleCheck = Callable[[AsyncSession, Project, dict], Awaitable[bool]]
Changes = Callable[[AsyncSession, Project, dict], Awaitable[list[str] | None]]

EXECUTORS: dict[str, Executor] = {}
_STALE: dict[str, StaleCheck] = {}
_CHANGES: dict[str, Changes] = {}


def register(
    call: str, executor: Executor, is_stale: StaleCheck, changes: Changes | None = None
) -> None:
    """The kind of request `call`: how it runs once approved, when it is out of date, and
    (optionally) which fields it changes, for the owner's list."""
    EXECUTORS[call] = executor
    _STALE[call] = is_stale
    if changes is not None:
        _CHANGES[call] = changes
    else:
        _CHANGES.pop(call, None)


def args(r: TokenRequest) -> dict[str, Any]:
    """What the executor and its checks get: the payload with the pin's keys."""
    return {**(r.pin_json or {}), **(r.payload_json or {})}


def _one_line(text: str) -> str:
    return " ".join(text.split())[:SUMMARY_MAX]


async def create(
    db: AsyncSession,
    token: PersonalToken,
    call: str,
    project: Project,
    summary: str,
    pin: dict[str, Any],
    payload: dict[str, Any],
) -> TokenRequest:
    """A pending request of `token` about `project` (the caller commits)."""
    r = TokenRequest(
        token_id=token.id,
        owner_id=token.owner_id,
        project_id=project.id,
        call=call,
        summary=_one_line(summary),
        pin_json=dict(pin),
        payload_json=dict(payload),
        status="pending",
        created_at=datetime.now(UTC),
    )
    db.add(r)
    await db.flush()
    return r


def _iso(dt: datetime | None) -> str | None:
    return None if dt is None else dt.astimezone(UTC).isoformat().replace("+00:00", "Z")


def request_view(r: TokenRequest, name: str | None = None) -> dict[str, Any]:
    """The request as the token and the owner see it; `name` is the agent's shown name."""
    return {
        "id": r.id,
        "call": r.call,
        "agent": {"id": r.project_id, "name": name},
        "summary": r.summary,
        "status": r.status,
        "created_at": _iso(r.created_at),
        "decided_at": _iso(r.decided_at),
        "result": r.result_json,
        "error": r.error,
    }


async def names(db: AsyncSession, rows: Sequence[TokenRequest]) -> dict[str, str]:
    """The shown names of the requests' agents."""
    ids = {r.project_id for r in rows}
    if not ids:
        return {}
    found = await db.execute(
        join_shown_name(select(Project.id, shown_name()).select_from(Project)).where(
            Project.id.in_(ids)
        )
    )
    return {pid: name for pid, name in found.all() if name}


async def view(db: AsyncSession, r: TokenRequest) -> dict[str, Any]:
    return request_view(r, (await names(db, [r])).get(r.project_id))


def _cutoff(now: datetime) -> datetime:
    return now - EXPIRES_AFTER


async def expire(db: AsyncSession, *, owner_id: str | None = None, token_id: str | None = None):
    """Marks pending requests older than 7 days `expired` (the caller commits)."""
    now = datetime.now(UTC)
    stmt = update(TokenRequest).where(
        TokenRequest.status == "pending", TokenRequest.created_at <= _cutoff(now)
    )
    if owner_id is not None:
        stmt = stmt.where(TokenRequest.owner_id == owner_id)
    if token_id is not None:
        stmt = stmt.where(TokenRequest.token_id == token_id)
    await db.execute(stmt.values(status="expired", decided_at=now))


async def count_pending(db: AsyncSession, owner_id: str) -> int:
    n = await db.scalar(
        select(func.count())
        .select_from(TokenRequest)
        .where(
            TokenRequest.owner_id == owner_id,
            TokenRequest.status == "pending",
            TokenRequest.created_at > _cutoff(datetime.now(UTC)),
        )
    )
    return n or 0


async def is_stale(db: AsyncSession, r: TokenRequest, project: Project | None = None) -> bool:
    """Whether a pending request's agent moved on (an unknown call counts as out of date)."""
    check = _STALE.get(r.call)
    if check is None:
        return True
    project = project or await db.get(Project, r.project_id)
    return project is None or await check(db, project, args(r))


async def changes(db: AsyncSession, r: TokenRequest) -> list[str] | None:
    hook = _CHANGES.get(r.call)
    if hook is None:
        return None
    project = await db.get(Project, r.project_id)
    return None if project is None else await hook(db, project, args(r))


async def decide(app: FastAPI, owner: User, request_id: str, approve: bool) -> TokenRequest:
    """The owner's answer. The row is locked for the whole decision, so a second click waits
    and then gets the first one's outcome; a request no longer pending is returned as is.
    Raises `OutsideRefused` (404) for a request that isn't the owner's."""
    async with app.state.sessionmaker() as db:
        r = await db.scalar(
            select(TokenRequest)
            .where(TokenRequest.id == request_id, TokenRequest.owner_id == owner.id)
            .with_for_update()
        )
        if r is None:
            raise OutsideRefused(404, NOT_FOUND)
        if r.status != "pending":
            await db.commit()
            return r
        now = datetime.now(UTC)
        project = await db.get(Project, r.project_id)
        if r.created_at <= _cutoff(now):
            r.status = "expired"
        elif not approve:
            r.status = "declined"
        elif project is None or await is_stale(db, r, project):
            r.status, r.error = "stale", OUT_OF_DATE
        else:
            r.status, r.result_json, r.error = await _execute(app, owner, project, r)
        r.decided_at = datetime.now(UTC)
        await db.commit()
        return r


async def _execute(
    app: FastAPI, owner: User, project: Project, r: TokenRequest
) -> tuple[str, dict | None, str | None]:
    """Runs the request's executor as the owner: (status, result, error)."""
    executor = EXECUTORS.get(r.call)
    if executor is None:
        log.error("no executor for token request call %s", r.call)
        return "failed", None, FAILED
    try:
        result = await executor(app, owner, project, args(r))
    except OutsideRefused as exc:
        return "failed", None, exc.sentence
    except HTTPException as exc:  # a Studio function's own plain sentence
        sentence = exc.detail if isinstance(exc.detail, str) else FAILED
        return "failed", None, sentence
    except Exception:
        log.exception("token request %s (%s) failed", r.id, r.call)
        return "failed", None, FAILED
    return "approved", result, None


async def decline_for_token(db: AsyncSession, token_id: str) -> None:
    """A revoked token's pending requests end `declined` (the caller commits)."""
    await db.execute(
        update(TokenRequest)
        .where(TokenRequest.token_id == token_id, TokenRequest.status == "pending")
        .values(status="declined", decided_at=datetime.now(UTC))
    )
