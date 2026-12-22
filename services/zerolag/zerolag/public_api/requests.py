"""Confirmation requests: a personal token's call that would change what is live becomes a
`TokenRequest` the signed-in owner answers in Zerolag (never a token: no `/v1` or `/mcp` path
decides one).

Each kind of request (`call`) registers an executor, which does the change as the person
answering it (the owner, or a co-editor for the kinds they may make), an
`is_stale` check (the agent moved on since the request was made), and optionally `changes`
(the field names the owner's list shows). All three get the request's pin (`pin_json`: what
it acts on, `{"plan": n}`, `{"version": n}` or `{"improvement": id}`) and its payload (the
call's other arguments) as two separate dicts, so nothing the token sent can stand in for
the pin.

Approving is two steps: the request is marked `approving` and committed, then the executor
runs outside any lock and the request ends `approved` or `failed`. A second answer to an
`approving` request gets it back unchanged, so the executor runs once. A request left
`approving` over 15 minutes (the process stopped) ends `failed` and is never run again.

A pending request expires after 7 days. Both are checked whenever requests are read or
decided.

A result may hold a secret (a use token's plaintext, sealed, as `{"token": …}`): every view
shows only `{"token_shown": false}` (the requesting token's own reads say
`{"token_ready": true}`); `take_secret` hands it to that token once, only on its
`?reveal=token` read, and leaves `{"token_shown": true}`.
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
from zerolag.outside import tokens
from zerolag.outside.keys import OutsideRefused
from zerolag.outside.models import PersonalToken, TokenRequest

log = logging.getLogger(__name__)

OUT_OF_DATE = "This agent has changed since the request was made. Decline it and ask again."
NOT_FOUND = "That request wasn't found."
NOT_SHARED = "This agent isn't shared with you for editing any more, so this can't go ahead."
FAILED = "Something went wrong. Try again in a minute."
INTERRUPTED = "This request was interrupted. Ask again."
EXPIRES_AFTER = timedelta(days=7)
STUCK_AFTER = timedelta(minutes=15)
SUMMARY_MAX = 200
CONNECTION_CALL = "request_connection"  # the one kind of request a connection completes
USE_TOKEN_CALL = "request_use_token"  # a new use token: the owner sees its terms
OWNER_ANSWER = "owner_answer"  # the payload key `decide` gives the owner's own choices under

# (app, owner, project, pin, payload) -> result
Executor = Callable[[FastAPI, User, Project, dict, dict], Awaitable[dict]]
# (db, project, pin, payload) -> out of date?
StaleCheck = Callable[[AsyncSession, Project, dict, dict], Awaitable[bool]]
# (db, project, pin, payload) -> the field names it changes, or None
Changes = Callable[[AsyncSession, Project, dict, dict], Awaitable[list[str] | None]]

EXECUTORS: dict[str, Executor] = {}
_STALE: dict[str, StaleCheck] = {}
_CHANGES: dict[str, Changes] = {}
_EDIT: set[str] = set()  # kinds a co-editor's token may ask for on an agent shared with them


def register(
    call: str,
    executor: Executor,
    is_stale: StaleCheck,
    changes: Changes | None = None,
    *,
    edit: bool = False,
) -> None:
    """The kind of request `call`: how it runs once approved, when it is out of date, and
    (optionally) which fields it changes, for the answering person's list.

    Each gets the request's pin and payload separately. The executor runs as the person who
    answers it (the token's person: the agent's owner, or for an `edit` kind a co-editor,
    whose access it decides again) with its own sessions; it must return quickly (start long work, such as a deploy, in the
    background) and must never read or write `token_requests` rows: `decide` owns them. It
    raises `OutsideRefused` (or an `HTTPException` with a sentence) to fail with that
    sentence; any other error fails with a generic one.

    `edit`: a change a co-editor may make (keeping an improvement, approving a plan): its
    request may be about an agent shared with the person at edit level, and its executor
    decides their access again (`core.person_access`). Every other kind is on the person's
    own agents only."""
    EXECUTORS[call] = executor
    if edit:
        _EDIT.add(call)
    else:
        _EDIT.discard(call)
    _STALE[call] = is_stale
    if changes is not None:
        _CHANGES[call] = changes
    else:
        _CHANGES.pop(call, None)


def _pin(r: TokenRequest) -> dict[str, Any]:
    return dict(r.pin_json or {})


def _payload(r: TokenRequest) -> dict[str, Any]:
    return dict(r.payload_json or {})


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
    """A pending request of `token` about `project` (the caller commits). Refused with the
    bad-token sentence when the token was revoked since the call began."""
    await tokens.still_live(db, token.id)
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


SECRET = "token"  # a result's sealed secret
SHOWN = {"token_shown": True}


def _shown_result(result: dict | None) -> dict | None:
    """A result as any view shows it: a secret not yet taken is only said to be there."""
    if isinstance(result, dict) and SECRET in result:
        return {"token_shown": False}
    return result


async def take_secret(db: AsyncSession, r: TokenRequest, settings: Any) -> dict | None:
    """The request's secret as `{"token": plaintext}`, once: the row is locked and its result
    becomes `{"token_shown": true}` in the caller's transaction (commit it before answering).
    None when it holds none (or it was taken already). Only the requesting token's own read
    calls this."""
    from zerolag.assistant.runtime import unseal  # lazy: keeps this module light

    locked = await db.scalar(
        select(TokenRequest)
        .where(TokenRequest.id == r.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    result = locked.result_json if locked is not None else None
    if locked is None or not isinstance(result, dict) or SECRET not in result:
        return None
    plaintext = unseal(result[SECRET], settings)
    locked.result_json = dict(SHOWN)
    await db.flush()
    return {SECRET: plaintext}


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
        "result": _shown_result(r.result_json),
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
    """Marks pending requests older than 7 days `expired`, and requests left `approving` over
    15 minutes `failed` (interrupted; never run again). The caller commits."""
    now = datetime.now(UTC)
    scope = []
    if owner_id is not None:
        scope.append(TokenRequest.owner_id == owner_id)
    if token_id is not None:
        scope.append(TokenRequest.token_id == token_id)
    await db.execute(
        update(TokenRequest)
        .where(*scope, TokenRequest.status == "pending", TokenRequest.created_at <= _cutoff(now))
        .values(status="expired", decided_at=now)
    )
    await db.execute(
        update(TokenRequest)
        .where(
            *scope,
            TokenRequest.status == "approving",
            TokenRequest.decided_at <= now - STUCK_AFTER,
        )
        .values(status="failed", error=INTERRUPTED, decided_at=now)
    )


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
    return project is None or await check(db, project, _pin(r), _payload(r))


async def changes(db: AsyncSession, r: TokenRequest) -> list[str] | None:
    hook = _CHANGES.get(r.call)
    if hook is None:
        return None
    project = await db.get(Project, r.project_id)
    return None if project is None else await hook(db, project, _pin(r), _payload(r))


async def decide(
    app: FastAPI, owner: User, request_id: str, approve: bool, answer: dict | None = None
) -> TokenRequest:
    """The owner's answer. Raises `OutsideRefused` (404) for a request that isn't the owner's.
    `answer` holds what the owner chose beside yes (a connection request's `connection_id`):
    the executor gets it in the payload as `OWNER_ANSWER`, always the owner's, never the
    token's.

    The answering person is the token's (the agent's owner, or a co-editor for an `edit`
    kind). A request no longer pending (`approving` included) is returned as is. Otherwise,
    under the row's lock: past 7 days it ends `expired`; a no ends `declined`; a yes from a
    co-editor whose share went below edit since ends `stale` (`NOT_SHARED`); a yes on an agent
    that moved on ends `stale`; else it is marked `approving` and committed, and the
    executor then runs outside the lock, ending it `approved` or `failed`."""
    async with app.state.sessionmaker() as db:
        await expire(db, owner_id=owner.id)  # an interrupted approval ends before it is read
        r = await db.scalar(
            select(TokenRequest)
            .where(TokenRequest.id == request_id, TokenRequest.owner_id == owner.id)
            .with_for_update()
        )
        if r is None:
            await db.commit()
            raise OutsideRefused(404, NOT_FOUND)
        if r.status != "pending":
            await db.commit()
            return r
        project = await db.get(Project, r.project_id)
        if project is None or (project.owner_id != owner.id and r.call not in _EDIT):
            await db.commit()
            raise OutsideRefused(404, NOT_FOUND)
        now = datetime.now(UTC)
        r.decided_at = now
        if r.created_at <= _cutoff(now):
            r.status = "expired"
        elif not approve:
            r.status = "declined"
        elif not await _answerable(db, owner, project, r.call):
            r.status, r.error = "stale", NOT_SHARED  # the share went below edit since
        elif await is_stale(db, r, project):
            r.status, r.error = "stale", OUT_OF_DATE
        else:
            r.status = "approving"  # from here on, no other answer runs it
        await db.commit()
        if r.status != "approving":
            return r
        pin, payload, call = _pin(r), _payload(r), r.call
        payload.pop(OWNER_ANSWER, None)  # only ever the owner's
        if answer:
            payload[OWNER_ANSWER] = dict(answer)
    status, result, error = await _execute(app, owner, project, call, pin, payload, r.id)
    async with app.state.sessionmaker() as db:
        await db.execute(
            update(TokenRequest)
            .where(TokenRequest.id == r.id, TokenRequest.status == "approving")
            .values(status=status, result_json=result, error=error, decided_at=datetime.now(UTC))
        )
        await db.commit()
        done = await db.get(TokenRequest, r.id)
        assert done is not None  # the project's cascade is the only delete
        return done


async def _answerable(db: AsyncSession, person: User, project: Project, call: str) -> bool:
    """The request's agent is the person's own, or (a co-editor's kind) shared with them at
    edit level now."""
    if project.owner_id == person.id:
        return True
    if call not in _EDIT:
        return False
    from zerolag.orgs.access import share_level  # lazy: orgs imports more of the app

    return await share_level(db, person, "agent", project.owner_id, project.id) == "edit"


async def _execute(
    app: FastAPI,
    owner: User,
    project: Project,
    call: str,
    pin: dict[str, Any],
    payload: dict[str, Any],
    request_id: str,
) -> tuple[str, dict | None, str | None]:
    """Runs the request's executor as the owner: (status, result, error)."""
    executor = EXECUTORS.get(call)
    if executor is None:
        log.error("no executor for token request call %s", call)
        return "failed", None, FAILED
    try:
        result = await executor(app, owner, project, pin, payload)
    except OutsideRefused as exc:
        return "failed", None, exc.sentence
    except HTTPException as exc:  # a Studio function's own plain sentence
        sentence = exc.detail if isinstance(exc.detail, str) else FAILED
        return "failed", None, sentence
    except Exception:
        log.exception("token request %s (%s) failed", request_id, call)
        return "failed", None, FAILED
    return "approved", result, None


async def decline_for_token(db: AsyncSession, token_id: str) -> None:
    """A revoked token's pending requests end `declined` (the caller commits)."""
    await db.execute(
        update(TokenRequest)
        .where(TokenRequest.token_id == token_id, TokenRequest.status == "pending")
        .values(status="declined", decided_at=datetime.now(UTC))
    )
