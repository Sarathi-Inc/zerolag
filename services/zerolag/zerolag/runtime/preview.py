"""Test sessions for the Try tab, and the preview API.

Each person trying an agent has their own test session, keyed (project, person): the owner,
a co-editor, or (for a built chat or io agent) someone it is shared with for use.

Every session runs inside Zerolag: no image, no container. The native router serves it at
its `preview` scope, `AgentScope(project, "preview", session=<token id>)`, whose name is the
session's `container`; its runs, conversations, memories and tasks are rows of that scope,
removed when the session ends (and, for sessions of an earlier process, on startup). A task
agent's tasks run on Zerolag's DBOS; ending the session cancels them first (their status,
then their workflows). Agents need ZEROLAG_SECRET_KEY, so a session is refused without it,
as a deploy is.

The container path (`zl-preview-<slug or project id>`, the owner's; anyone else's adds
`-p<a tag of their id>`) is kept until plan 3 for kinds not in `config.TRIED_NATIVE`.

Every session's `AGENT_API_KEY` is made per session and held in memory only
(`app.state.preview_keys`): Zerolag calls the agent server-side with it, so it never reaches
the browser or the database. Its model token is a `preview` token of the person's own (their
account and caps pay), which the gateway refuses after 15 minutes (35 for a `task` agent's
long-running token), so a session is capped at that (then the person starts again). A reaper
stops sessions past that cap, idle for 30 minutes, or of someone who no longer reaches the
agent, every 60 seconds.

"Simulate a restart" restarts each of a task session's running tasks from its checkpoint
(`durable.restart_task`: no step runs twice); a container session (the kept path) got a data
volume (`zl-pdata-<ref>`) so the same agent ran again over the same tasks. Task agents are
tried by the owner and co-editors only; a task session's payer is its person, for the task
ceilings too (`agents.task.admission`). A Try task agent has no webhook secret.

Sessions never touch each other: one person's start, end or expiry leaves everyone else's
running, and each person's requests reach only their own session. An outside collaborator
tries the agent as the owner (the owner's session, on the helper allowance). Only a new
version (a revert or a release) stops every session of the project.

Assumes a single API process (sessions live in this process's memory); on startup every
session's rows (and every preview container) are removed, since no session survives a
restart.
"""

import asyncio
import contextlib
import hashlib
import json
import logging
import math
import secrets
import time
from collections.abc import AsyncIterator, Coroutine
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

import httpx
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi import Path as PathParam
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, StringConstraints
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.accounts.deps import Db, current_user
from zerolag.accounts.models import User
from zerolag.agents import config as agent_config
from zerolag.agents import router as native_router
from zerolag.agents import store
from zerolag.agents.scope import AgentScope, is_native, parse
from zerolag.agents.task import durable as task_durable
from zerolag.agents.task import store as task_store
from zerolag.builder.models import Project
from zerolag.builder.routes import Json
from zerolag.generate.models import Build
from zerolag.orgs.access import can
from zerolag.proxy.limits import (
    for_collaborator,
    for_own_session,
    json_for_collaborator,
    json_for_own_session,
)
from zerolag.proxy.tokens import PREVIEW_TOKEN_TTL, ModelToken, issue_token, token_ttl
from zerolag.runtime import agents
from zerolag.runtime.deploy import check_secret_key
from zerolag.runtime.models import PreviewRecord
from zerolag.runtime.target import (
    AGENT_DATA,
    BuildFailed,
    NameConflict,
    RunFailed,
    RuntimeUnavailable,
    container_name,
    preview_volume_name,
)
from zerolag.sharing.access import payer_id_of, usable_access

log = logging.getLogger(__name__)

SESSION_LIMIT = PREVIEW_TOKEN_TTL  # the model token's lifetime caps the session
TASK_TIME_CAP_MINUTES = 15  # a task preview's time limit, whatever the Try tab asks for
TASK_STREAM_READ_TIMEOUT_S = 60.0  # the agent sends a keep-alive every 15 s
SSE_IDLE_TOUCH_S = 30.0
LAST_EVENT_ID_MAX = 256
IDLE_LIMIT = timedelta(minutes=30)
REAP_INTERVAL_S = 60.0
HEALTH_TIMEOUT_S = 60.0
SHUTDOWN_TIMEOUT_S = 20.0
TOKEN_NAME = "Test session"
INPUT_MAX = 100_000
MAX_SESSIONS = 2  # live or starting test sessions per person
USE_TEMPLATES = ("chat", "io")  # what someone an agent is shared with for use may try

NOT_READY_MESSAGE = "Build and test the agent before trying it."
NOT_STARTED_MESSAGE = "Start a test session first."
ENDED_MESSAGE = "Your test session ended — start again."
DID_NOT_START_MESSAGE = "Your agent didn't start — try again."
IMAGE_FAILED_MESSAGE = "Zerolag couldn't build your agent's image — try again."
TIMEOUT_MESSAGE = "Your agent didn't answer in time."
UNREADABLE_MESSAGE = "Your agent sent a reply Zerolag couldn't read."
REJECTED_MESSAGE = "The agent rejected Zerolag's test session — start it again."
HIDDEN_MESSAGE = "The agent's reply couldn't be shown."
TOO_MANY_MESSAGE = "You already have two test sessions running — end one first."
NOT_A_TASK_MESSAGE = "This agent doesn't run long tasks, so there is nothing to show here."
TASK_BODY_MESSAGE = "Send the task as a JSON object."
TASK_LIMITS_MESSAGE = "The task's limits must be a JSON object."

Key = tuple[str, str]  # (project id, person id): one test session each


@dataclass(eq=False)
class PreviewSession:
    """One person's test session. Compared by identity: a stale request holding an older
    session can never stop a newer one of the same person (they share a container name)."""

    container: str
    token_id: str
    build_id: str
    owner_id: str
    started_at: datetime
    expires_at: datetime
    model_token: str = field(repr=False, default="")  # memory only, for the reply check
    task: bool = False  # a long-running agent: task routes, a volume, a restart
    # What a restart runs again (memory only: the env holds the session's keys).
    tag: str = ""
    env: dict[str, str] = field(repr=False, default_factory=dict)
    volumes: dict[str, str] = field(default_factory=dict)
    # The built plan's task time limit in minutes (None: unreadable), for the task clamp.
    plan_minutes: float | None = None
    project_id: str = ""
    # Whose session it is: the account its token spends on (the owner's, a co-editor's or
    # a person's the agent is shared with for use). Only that person's requests use it.
    person_id: str = ""

    @property
    def key(self) -> Key:
        return (self.project_id, self.person_id or self.owner_id)


class _NotReady(Exception):
    pass


class _TooMany(Exception):
    pass


class _NotForUse(Exception):
    """A task agent's session, for someone who may only use the agent."""


# `expected` for stop_preview: ANY stops whatever runs; None only a record with no session.
ANY: Any = object()


def init_state(app: FastAPI) -> None:
    app.state.preview_keys = {}  # (project, person) -> the session's AGENT_API_KEY (memory)
    app.state.previews = {}  # (project, person) -> PreviewSession
    app.state.preview_starts = {}  # (project, person) -> the start in flight
    app.state.preview_locks = {}  # (project, person) -> lock serialising its start and stop
    app.state.preview_reaper = None


def _lock(app: FastAPI, key: Key) -> asyncio.Lock:
    locks: dict[Key, asyncio.Lock] = app.state.preview_locks
    if key not in locks:
        locks[key] = asyncio.Lock()
    return locks[key]


def _now() -> datetime:
    return datetime.now(UTC)


def _iso(dt: datetime | None) -> str | None:
    return dt.astimezone(UTC).isoformat().replace("+00:00", "Z") if dt else None


def live_session(app: FastAPI, key: Key, now: datetime | None = None) -> PreviewSession | None:
    """This person's running session of the project, unless it has expired."""
    session = app.state.previews.get(key)
    if (
        session is None
        or key not in app.state.preview_keys
        or (now or _now()) >= session.expires_at
    ):
        return None
    return session


def _names(ref: str, person_id: str, owner_id: str) -> tuple[str, str]:
    """The session's container and task volume. The owner's keep the agent's own names;
    anyone else's add `-p<a tag of their id>` (hostname-safe, and at most 63 characters with
    the longest slug)."""
    if person_id != owner_id:
        ref = f"{ref}-p{hashlib.sha256(person_id.encode()).hexdigest()[:10]}"
    return container_name("preview", ref), preview_volume_name(ref)


# --- start / stop / reap --------------------------------------------------------------------


async def _start(app: FastAPI, key: Key, allow_task: bool) -> PreviewSession:
    async with _lock(app, key):
        return await _start_locked(app, key, allow_task)


async def _start_locked(app: FastAPI, key: Key, allow_task: bool = True) -> PreviewSession:
    """Start this person's session (`key`: project, person), or return the running one.
    The session's token is the person's: their account and caps pay."""
    project_id, person = key
    target = app.state.target
    async with app.state.sessionmaker() as s:
        project = await s.get(Project, project_id)
        build = await agents.current_build(s, project_id)
        if project is None or project.status != "ready" or build is None:
            raise _NotReady
        runtime = await agents.runtime_for(s, project)
        ref = runtime.slug or project.id
        owner_id, build_id, runtime_id = project.owner_id, build.id, runtime.id
        model = await agents.model_of(s, build)
        tools = await agents.tools_of(s, build)
        task = await agents.task_of(s, build)
        plan = await agents.plan_of(s, build)
        native = agent_config.tried_natively(str(plan.get("template") or ""))
        await s.commit()  # no connection held from here while the agent starts
    if task and not allow_task:
        raise _NotForUse

    current = live_session(app, key)
    if (
        current is not None
        and current.build_id == build_id
        and await target.status(current.container) == "running"
    ):
        return current
    if native:  # a session's secrets stay in memory, but agents need the key (as a deploy)
        check_secret_key(app.state.settings)
    if (old := app.state.previews.get(key)) is not None:  # expired, gone or older
        await _stop_locked(app, key, old)

    if native:
        return await _start_native(app, key, owner_id, build_id, runtime_id, tools, task)
    name, volume = _names(ref, person, owner_id)
    tag = await agents.ensure_image(app, ref, build_id)
    if task:  # a new session starts with no data: only a restart keeps the volume
        await target.remove(name)
        await target.remove_volume(volume)
    async with app.state.sessionmaker() as s:
        # Issued after the image build, so the session gets the token's full lifetime.
        plaintext, token = await issue_token(
            s,
            person,
            "preview",
            TOKEN_NAME,
            # anyone else's token carries the project: the agent's knowledge resolves through
            # their share, and the owner's runtime counts only the owner's spend
            agent_id=runtime_id if person == owner_id else project_id,
            tools=tools,
            max_tool_calls=agents.tool_call_limit(task) if task else None,
            long_running=task is not None,
        )
        await s.commit()
    started = token.created_at
    lifetime = token_ttl("preview", long_running=task is not None) or SESSION_LIMIT
    volumes = {volume: AGENT_DATA} if task else {}
    session = PreviewSession(
        name, token.id, build_id, owner_id, started, started + lifetime, plaintext,
        task=task is not None, tag=tag, volumes=volumes,
        plan_minutes=plan_time_minutes(task) if task else None,
        project_id=project_id, person_id=person,
    )  # fmt: skip
    agent_key = secrets.token_urlsafe(32)
    app.state.previews[key] = session
    app.state.preview_keys[key] = agent_key
    try:
        env = agents.agent_env(app, model, plaintext, agent_key)
        session.env = env
        await agents.run_image(
            app, name, tag, env, agents.labels(owner_id, project_id), "preview", volumes=volumes
        )
        await agents.wait_healthy(app, name, HEALTH_TIMEOUT_S)
        async with app.state.sessionmaker() as s:
            await s.merge(
                PreviewRecord(
                    project_id=project_id,
                    person_id=person,
                    container=name,
                    started_at=started,
                    last_used_at=started,
                )
            )
            await s.commit()
    except BaseException:
        await _shielded(_stop_locked(app, key, session))
        raise
    return session


async def _start_native(
    app: FastAPI,
    key: Key,
    owner_id: str,
    build_id: str,
    runtime_id: str,
    tools: list[str],
    task: Any = None,
) -> PreviewSession:
    """A session served by the native router: no image, no container. Its scope is named
    after its model token, so each session's rows are its own. The token is the person's, as
    `_start_locked`'s; a task agent's (`task`: its plan's task section) is long-running, with
    the plan's tool-call limit, and the session is the token's. It is always there: the
    session's tasks read it (`durable.task_ctx`) while the session lives."""
    project_id, person = key
    async with app.state.sessionmaker() as s:
        plaintext, token = await issue_token(
            s,
            person,
            "preview",
            TOKEN_NAME,
            agent_id=runtime_id if person == owner_id else project_id,  # as `_start_locked`
            tools=tools,
            max_tool_calls=agents.tool_call_limit(task) if task else None,
            long_running=task is not None,
        )
        await s.commit()
    started = token.created_at
    lifetime = token_ttl("preview", long_running=task is not None) or SESSION_LIMIT
    name = AgentScope(project_id, "preview", session=token.id).name()
    session = PreviewSession(
        name, token.id, build_id, owner_id, started, started + lifetime, plaintext,
        task=task is not None, plan_minutes=plan_time_minutes(task) if task else None,
        project_id=project_id, person_id=person,
    )  # fmt: skip
    app.state.previews[key] = session
    app.state.preview_keys[key] = secrets.token_urlsafe(32)
    try:
        async with app.state.sessionmaker() as s:
            await s.merge(
                PreviewRecord(
                    project_id=project_id,
                    person_id=person,
                    container=name,
                    started_at=started,
                    last_used_at=started,
                )
            )
            await s.commit()
    except BaseException:
        await _shielded(_stop_locked(app, key, session))
        raise
    return session


async def _shielded(coro: Coroutine[Any, Any, None]) -> None:
    """Cleanup that a cancellation can't interrupt; a failure is logged, never raised."""
    task = asyncio.ensure_future(coro)
    with contextlib.suppress(BaseException):
        await asyncio.shield(task)


def _retrieve(task: "asyncio.Task[Any]") -> None:
    if not task.cancelled():
        task.exception()  # a start nobody awaited any more: don't warn


def _sessions_of(app: FastAPI, person_id: str, besides: Key) -> int:
    """The person's other live or starting sessions (each spends on their account)."""
    now = _now()
    live = {
        k for k in app.state.previews if k[1] == person_id and live_session(app, k, now) is not None
    }
    starting = {k for k in app.state.preview_starts if k[1] == person_id}
    return len((live | starting) - {besides})


async def ensure_preview(
    app: FastAPI,
    project_id: str,
    owner_id: str,
    payer_id: str | None = None,
    *,
    allow_task: bool = True,
) -> PreviewSession:
    """Start the person's session of the project, or join their start in flight, or return
    their running one. The start runs in its own task, so a dropped request doesn't abandon it
    half-way. `payer_id`: whose session (a co-editor, or someone the agent is shared with for
    use; None: the owner). Raises `_TooMany` when that person already has MAX_SESSIONS other
    sessions, and `_NotForUse` for a task agent when `allow_task` is off."""
    key: Key = (project_id, payer_id or owner_id)
    starts: dict[Key, asyncio.Task[PreviewSession]] = app.state.preview_starts
    task = starts.get(key)
    if task is None:
        # No await between the count and registering the start: the cap can't be raced.
        if _sessions_of(app, key[1], key) >= MAX_SESSIONS:
            raise _TooMany
        task = asyncio.create_task(_start(app, key, allow_task))
        starts[key] = task

        def done(_t: "asyncio.Task[Any]", task=task) -> None:
            if starts.get(key) is task:
                starts.pop(key, None)

        task.add_done_callback(done)
        task.add_done_callback(_retrieve)
    session = await asyncio.shield(task)
    if session.task and not allow_task:  # joined a start that someone allowed more
        raise _NotForUse
    return session


async def _keys_of(app: FastAPI, project_id: str) -> set[Key]:
    """Every session of the project: those in memory and those recorded."""
    async with app.state.sessionmaker() as s:
        recorded = await s.scalars(
            select(PreviewRecord.person_id).where(PreviewRecord.project_id == project_id)
        )
        keys = {(project_id, p) for p in recorded}
    return keys | {k for k in app.state.previews if k[0] == project_id}


async def stop_preview(
    app: FastAPI, project_id: str, expected: Any = ANY, person_id: str | None = None
) -> None:
    """Remove the container, revoke its model token and forget its key.

    `expected` is the session the caller saw: when that person's current session is not that
    one (a newer session started since), nothing is stopped. ANY stops whatever runs; None
    stops only a stale record with no session in memory. `person_id`: only that person's
    session; else the one `expected` names, or (ANY or None) every session of the project:
    a new version, so the next message starts on it."""
    if isinstance(expected, PreviewSession):
        keys = {expected.key}
    elif person_id is not None:
        keys = {(project_id, person_id)}
    else:
        keys = await _keys_of(app, project_id)
    for key in keys:
        await _stop(app, key, expected)


async def _stop(app: FastAPI, key: Key, expected: Any = ANY) -> None:
    async with _lock(app, key):
        await _stop_locked(app, key, expected)


async def _stop_locked(app: FastAPI, key: Key, expected: Any = ANY) -> None:
    if expected is not ANY and app.state.previews.get(key) is not expected:
        return
    session: PreviewSession | None = app.state.previews.pop(key, None)
    app.state.preview_keys.pop(key, None)
    project_id, person_id = key
    mine = (PreviewRecord.project_id == project_id) & (PreviewRecord.person_id == person_id)
    async with app.state.sessionmaker() as s:
        recorded = await s.scalar(select(PreviewRecord.container).where(mine))
        name = session.container if session else recorded
        await s.commit()  # no connection held while the container is removed
        scope = parse(name) if name else None
        if name and scope is not None:  # a native session: its agent app and rows go
            try:
                await native_router.forget(app, name)
                await store.delete_scope(app.state.sessionmaker, scope)
            except Exception:
                log.exception("could not remove the test session %s", name)
            await _end_tasks(app, scope)
        elif name:
            try:
                await app.state.target.remove(name)
            except RuntimeUnavailable:
                pass
            except Exception:
                log.exception("could not remove preview container %s", name)
        if session is not None and session.task and person_id != session.owner_id:
            # someone else's task data goes with their session (the owner's is kept until
            # their next session starts)
            for volume in session.volumes:
                try:
                    await app.state.target.remove_volume(volume)
                except RuntimeUnavailable:
                    pass
                except Exception:
                    log.exception("could not remove preview volume %s", volume)
        if session is not None:
            token = await s.get(ModelToken, session.token_id)
            if token is not None and token.revoked_at is None:
                token.revoked_at = _now()
        await s.execute(delete(PreviewRecord).where(mine))
        await s.commit()


async def _end_tasks(app: FastAPI, scope: AgentScope) -> None:
    """A native session's tasks end with it: cancelled (status first, then their workflows),
    then the scope's task rows go. Each tried on its own: the rows never outlive the session
    because a workflow couldn't be cancelled (a task whose row is gone stops at its next
    step)."""
    try:
        await task_durable.cancel_scope(app, scope)
    except Exception:
        log.exception("could not cancel the test session's tasks")
    try:
        await task_store.delete_task_scope(app.state.sessionmaker, scope)
    except Exception:
        log.exception("could not remove the test session's tasks")


def _limit_of(app: FastAPI, key: Key) -> timedelta:
    """How long this session may last (a task agent's token lives longer)."""
    session = app.state.previews.get(key)
    return session.expires_at - session.started_at if session else SESSION_LIMIT


async def _still_reaches(db: AsyncSession, session: PreviewSession) -> bool:
    """Whether the session's person may still try the agent: the owner always; anyone else
    while a share (or a collaborator row) lets them use it, or edit it for a task agent."""
    if session.person_id in ("", session.owner_id):
        return True
    project = await db.get(Project, session.project_id)
    person = await db.get(User, session.person_id)
    if project is None or person is None or person.disabled_at is not None:
        return False
    action = "edit" if session.task else "use"
    return await can(db, person, action, "agent", project.owner_id, project.id)


async def reap(app: FastAPI, now: datetime | None = None) -> None:
    """Stop sessions past their 15-minute cap or idle for 30 minutes, sessions of people who
    no longer reach the agent (a withdrawn share, a co-editor who left), and preview records
    this process has no session for. Each stop names the session it saw, so a session started
    meanwhile is left alone."""
    now = now or _now()
    due: dict[Key, PreviewSession | None] = {
        k: sess for k, sess in app.state.previews.items() if now >= sess.expires_at
    }
    async with app.state.sessionmaker() as s:
        rows = await s.execute(
            select(
                PreviewRecord.project_id,
                PreviewRecord.person_id,
                PreviewRecord.started_at,
                PreviewRecord.last_used_at,
            )
        )
        for pid, person, started, used in rows.all():
            key = (pid, person)
            last = used or started
            if (
                key not in app.state.previews
                or (last is not None and now - last >= IDLE_LIMIT)
                or (started is not None and now - started >= _limit_of(app, key))
            ):
                due.setdefault(key, app.state.previews.get(key))
        for key, sess in list(app.state.previews.items()):
            if key in due:
                continue
            try:
                if not await _still_reaches(s, sess):
                    due[key] = sess
            except Exception:  # one check failing never stops the pass
                log.exception("could not check who may still try %s", key[0])
                await s.rollback()
        await s.commit()
    for key, seen in due.items():
        if key in app.state.preview_starts:  # a start owns it; it checks expiry itself
            continue
        try:
            await _stop(app, key, seen)
        except Exception:
            log.exception("could not stop the preview of %s", key[0])


async def _reap_forever(app: FastAPI) -> None:
    while True:
        await asyncio.sleep(REAP_INTERVAL_S)
        try:
            await reap(app)
        except Exception:
            log.exception("the preview reaper failed")


async def startup(app: FastAPI) -> None:
    """No session survives a restart: clear preview records and remove every preview
    container (only Zerolag-labelled ones) and every native session's rows (its tasks too),
    and the rows of build checks a restart cut short, then start the reaper. Each cleanup is
    tried on its own. The API's startup runs it before DBOS launches (and so before the
    task agents' `recover`): a removed task's workflow that DBOS resumes finds no task and
    stops, and `recover` never sees it."""
    try:
        await store.delete_env(app.state.sessionmaker, "preview")
    except Exception:
        log.exception("could not clear the Try sessions' rows")
    try:
        await store.delete_env(app.state.sessionmaker, "check")
    except Exception:
        log.exception("could not clear the build checks' rows")
    try:
        await task_store.delete_task_env(app.state.sessionmaker, "preview")
    except Exception:
        log.exception("could not clear the Try sessions' tasks")
    try:
        await task_store.delete_task_env(app.state.sessionmaker, "check")
    except Exception:
        log.exception("could not clear the build checks' tasks")
    try:
        async with app.state.sessionmaker() as s:
            await s.execute(delete(PreviewRecord))
            await s.commit()
    except Exception:
        log.exception("could not clear preview records")
    try:
        await app.state.target.remove_orphans("preview", keep=set())
    except RuntimeUnavailable:
        log.info("no Docker daemon: preview containers aren't available")
    except Exception:
        log.exception("could not remove orphaned preview containers")
    app.state.preview_reaper = asyncio.create_task(_reap_forever(app))  # strong ref


async def shutdown(app: FastAPI) -> None:
    """Stop the reaper, cancel starts in flight (each cleans up after itself), then stop
    every session."""
    reaper: asyncio.Task[None] | None = app.state.preview_reaper
    if reaper is not None:
        reaper.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await reaper
    try:
        async with asyncio.timeout(SHUTDOWN_TIMEOUT_S):
            starts = list(app.state.preview_starts.values())
            for t in starts:
                t.cancel()
            if starts:
                await asyncio.gather(*starts, return_exceptions=True)
            for key in list(app.state.previews):
                await _stop(app, key)
    except Exception:
        log.exception("could not stop every preview on shutdown")


# --- routes ---------------------------------------------------------------------------------

router = APIRouter(prefix="/api/projects", tags=["preview"])

AgentId = Annotated[str, PathParam(pattern=r"^[A-Za-z0-9_-]{1,128}$")]
Text = Annotated[str, StringConstraints(min_length=1, max_length=INPUT_MAX)]


async def try_page(db: AsyncSession, project: Project) -> dict[str, Any] | None:
    """What the Try page of a shared agent shows someone it is shared with for use (its
    template, and whether it remembers: the "Clear memory" line), or None when they may not
    try it: only a built chat or io agent (never a task agent, nor an AI employee: that has
    its own page)."""
    if project.status != "ready":
        return None
    build = await agents.current_build(db, project.id)
    plan = await agents.plan_of(db, build) if build is not None else {}
    if plan.get("template") not in USE_TEMPLATES:
        return None
    return {"template": plan["template"], "hasMemory": bool(plan.get("memory"))}


async def open_for_use(db: AsyncSession, project: Project) -> bool:
    return await try_page(db, project) is not None


async def _owned(
    request: Request, project_id: str, db: Db, user: Annotated[User, Depends(current_user)]
) -> Project:
    """The owner, a co-editor, a collaborator (who acts as the owner), or someone a built chat
    or io agent is shared with for use. Resolved before the body is validated, so a stranger's
    project is a 404 first. Anyone who no longer reaches it gets 404 and their session (if
    any) ends. Nobody but the owner reads the owner's spending refusals, and nobody reads
    another person's amount (`_redaction`)."""
    try:
        access = await usable_access(project_id, db, user)
        if access.role == "user" and not await open_for_use(db, access.project):
            raise HTTPException(status_code=404, detail="Not found")
    except HTTPException:
        await db.commit()
        if (project_id, user.id) in request.app.state.previews:
            await stop_preview(request.app, project_id, person_id=user.id)
        raise
    request.state.collaborator = access.role != "owner"
    # whose session this is (it spends on their account): the co-editor's or the person's
    # own, else the owner's (the owner, and an outside collaborator on the helper allowance)
    person = access.user.id if access.role == "user" else payer_id_of(access)
    request.state.payer = person or access.project.owner_id
    # their own session of someone else's agent: refusals in it are their own limit's
    request.state.own_session = request.state.payer != access.project.owner_id
    request.state.allow_task = access.role != "user"
    await db.commit()  # hold no connection while the agent starts or answers
    return access.project


Owned = Annotated[Project, Depends(_owned)]


class RunBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    input: Text


class MessageBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    message: Text


def _state(status: str, session: PreviewSession | None = None) -> dict[str, Any]:
    return {"status": status, "expiresAt": _iso(session.expires_at) if session else None}


@router.post("/{project_id}/preview")
async def start_preview(request: Request, _json: Json, project: Owned) -> dict[str, Any]:
    if project.status != "ready":
        raise HTTPException(status_code=409, detail=NOT_READY_MESSAGE)
    try:
        session = await ensure_preview(
            request.app,
            project.id,
            project.owner_id,
            _payer(request, project),
            allow_task=getattr(request.state, "allow_task", True),
        )
    except _NotForUse:
        raise HTTPException(status_code=404, detail="Not found") from None
    except _TooMany:
        raise HTTPException(status_code=409, detail=TOO_MANY_MESSAGE) from None
    except _NotReady:
        raise HTTPException(status_code=409, detail=NOT_READY_MESSAGE) from None
    except RuntimeUnavailable as e:
        raise HTTPException(status_code=503, detail=str(e)) from None
    except NameConflict as e:
        raise HTTPException(status_code=409, detail=str(e)) from None
    except RunFailed as e:
        raise HTTPException(status_code=503, detail=str(e)) from None
    except BuildFailed as e:
        log.warning("preview image for %s failed to build: %s", project.id, e)
        raise HTTPException(status_code=503, detail=IMAGE_FAILED_MESSAGE) from None
    except agents.AgentDidNotStart as e:
        log.warning("preview of %s didn't start: %s", project.id, e)
        raise HTTPException(status_code=502, detail=DID_NOT_START_MESSAGE) from None
    return _state("running", session)


@router.get("/{project_id}/preview")
async def get_preview(request: Request, project: Owned) -> dict[str, Any]:
    key = _key(request, project)
    if key in request.app.state.preview_starts:
        return _state("starting")
    session = live_session(request.app, key)  # this person's own: never anyone else's
    return _state("running", session) if session else _state("stopped")


@router.delete("/{project_id}/preview")
async def end_preview(request: Request, _json: Json, project: Owned) -> dict[str, Any]:
    person = _payer(request, project)
    starting = request.app.state.preview_starts.get((project.id, person))
    if starting is not None:  # let the start finish (or fail), then stop it
        with contextlib.suppress(Exception):
            await asyncio.shield(starting)
    await stop_preview(request.app, project.id, person_id=person)  # only this person's
    return _state("stopped")


async def _open_session(
    request: Request, project: Project, *, task: bool = False
) -> tuple[PreviewSession, str]:
    """The project's live session and its key, counted as used. `task`: the agent must be
    a long-running one (404 with a sentence when it isn't)."""
    app = request.app
    # only this person's own session: anyone else's spends on their account
    session: PreviewSession | None = app.state.previews.get(_key(request, project))
    key: str | None = app.state.preview_keys.get(_key(request, project))
    if session is None or key is None:
        raise HTTPException(status_code=409, detail=NOT_STARTED_MESSAGE)
    now = _now()
    if now >= session.expires_at:
        await stop_preview(app, project.id, session)
        raise HTTPException(status_code=409, detail=ENDED_MESSAGE)
    if task and not session.task:
        raise HTTPException(status_code=404, detail=NOT_A_TASK_MESSAGE)
    await _touch(app, session.key, now)
    return session, key


async def _touch(app: FastAPI, key: Key, now: datetime) -> None:
    async with app.state.sessionmaker() as s:  # a short session: none held during the call
        await s.execute(
            update(PreviewRecord)
            .where(PreviewRecord.project_id == key[0], PreviewRecord.person_id == key[1])
            .values(last_used_at=now)
        )
        await s.commit()


def _hides_secret(text: str, session: PreviewSession, key: str) -> bool:
    return key in text or bool(session.model_token and session.model_token in text)


PREVIEW_USER = "preview"
PREVIEW_USER_HEADER = "X-User-Id"


async def _has_memory(app: FastAPI, session: PreviewSession) -> bool:
    async with app.state.sessionmaker() as s:
        build = await s.get(Build, session.build_id)
        plan = await agents.plan_of(s, build) if build is not None else {}
    return bool(plan.get("memory"))


async def _proxy(
    request: Request,
    project: Project,
    method: str,
    path: str,
    body: Any = None,
    *,
    task: bool = False,
    as_user: bool = False,
) -> Response:
    """`as_user`: send `X-User-Id: preview` when the session's plan has memory."""
    app = request.app
    session, key = await _open_session(request, project, task=task)
    headers = (
        {PREVIEW_USER_HEADER: PREVIEW_USER} if as_user and await _has_memory(app, session) else None
    )
    try:
        if headers:
            r = await agents.call_agent(
                app, session.container, key, method, path, body, headers=headers
            )
        else:
            r = await agents.call_agent(app, session.container, key, method, path, body)
    except httpx.TimeoutException:
        raise HTTPException(status_code=504, detail=TIMEOUT_MESSAGE) from None
    except (httpx.TransportError, RuntimeUnavailable):
        await stop_preview(app, project.id, session)  # its container is gone
        raise HTTPException(status_code=409, detail=ENDED_MESSAGE) from None
    if r.status_code in (401, 403):  # never passed on: the studio would read it as a logout
        log.warning("preview agent of %s refused its key (%s)", project.id, r.status_code)
        raise HTTPException(status_code=502, detail=REJECTED_MESSAGE)
    if _hides_secret(r.text, session, key):
        log.warning("preview agent of %s echoed a session secret; reply withheld", project.id)
        raise HTTPException(status_code=502, detail=HIDDEN_MESSAGE)
    if r.status_code == 204:
        return Response(status_code=204)
    try:
        content = r.json()
    except ValueError:
        raise HTTPException(status_code=502, detail=UNREADABLE_MESSAGE) from None
    # the agent's JSON, as is (a collaborator never sees the owner's limit in it)
    return JSONResponse(_seen(request, content), status_code=r.status_code)


def _payer(request: Request, project: Project) -> str:
    """Whose test session this is: the account it spends on (`_owned`)."""
    return getattr(request.state, "payer", None) or project.owner_id


def _key(request: Request, project: Project) -> Key:
    return (project.id, _payer(request, project))


def _redaction(request: Request) -> Any:
    """How the person reads spending refusals in the agent's replies (None: as they are, the
    owner's own). Their own session of someone else's agent (`own_session`: a co-editor's or
    a person's it is shared with for use) was refused by their own limit: `OWN_LIMIT_MESSAGE`,
    never the owner's, with no amount. An outside collaborator, on the owner's session: the
    owner's refusals as `OWNER_LIMIT_MESSAGE`."""
    if getattr(request.state, "own_session", False):
        return for_own_session
    if getattr(request.state, "collaborator", False):
        return for_collaborator
    return None


def _seen(request: Request, content: Any) -> Any:
    """The agent's reply (its JSON) as the person sees it (`_redaction`)."""
    redact = _redaction(request)
    if redact is None:
        return content
    return (
        json_for_own_session(content)
        if redact is for_own_session
        else json_for_collaborator(content)
    )


@router.post("/{project_id}/preview/runs")
async def preview_run(request: Request, _json: Json, project: Owned, body: RunBody) -> JSONResponse:
    return await _proxy(request, project, "POST", "/v1/runs", {"input": body.input})


@router.get("/{project_id}/preview/runs/{run_id}")
async def preview_get_run(run_id: AgentId, request: Request, project: Owned) -> JSONResponse:
    return await _proxy(request, project, "GET", f"/v1/runs/{run_id}", as_user=True)


@router.post("/{project_id}/preview/conversations")
async def preview_conversation(request: Request, _json: Json, project: Owned) -> JSONResponse:
    return await _proxy(request, project, "POST", "/v1/conversations", as_user=True)


@router.post("/{project_id}/preview/conversations/{conversation_id}/messages")
async def preview_message(
    conversation_id: AgentId, request: Request, _json: Json, project: Owned, body: MessageBody
) -> JSONResponse:
    path = f"/v1/conversations/{conversation_id}/messages"
    return await _proxy(request, project, "POST", path, {"message": body.message}, as_user=True)


@router.delete("/{project_id}/preview/memory", status_code=204)
async def preview_clear_memory(request: Request, project: Owned) -> Response:
    """Forget the "preview" user: the agent's own `DELETE /v1/users/preview`."""
    return await _proxy(request, project, "DELETE", f"/v1/users/{PREVIEW_USER}")


# --- task agents ----------------------------------------------------------------------------


def _with_query(request: Request, path: str) -> str:
    q = request.url.query
    return f"{path}?{q}" if q else path


class BadTask(Exception):
    """A task request Zerolag won't forward; the message is the sentence to show."""


def _minutes(value: Any) -> float | None:
    """A finite number of minutes, or None (a bool, a string, NaN or an infinity)."""
    numeric = isinstance(value, int | float) and not isinstance(value, bool)
    return value if numeric and math.isfinite(value) else None


def plan_time_minutes(task: Any) -> float | None:
    """The plan's `limits.timeMinutes`, or None when it can't be read."""
    limits = task.get("limits") if isinstance(task, dict) else None
    if not isinstance(limits, dict):
        return None
    return _minutes(limits.get("timeMinutes", limits.get("time_minutes")))


def clamp_task_body(body: Any, plan_minutes: float | None = None) -> dict[str, Any]:
    """The task request with `limits.time_minutes` at most TASK_TIME_CAP_MINUTES. The cap
    is the plan's time when that is lower (so a task that names no time never asks for more
    than the agent allows), else TASK_TIME_CAP_MINUTES. A given time is lowered to
    TASK_TIME_CAP_MINUTES when above; a missing one, or one that isn't a finite number (a
    string the agent might coerce, NaN or an infinity), becomes the cap. Raises `BadTask`
    with a sentence for a body or limits that is not an object."""
    if not isinstance(body, dict):
        raise BadTask(TASK_BODY_MESSAGE)
    limits = body.get("limits")
    if limits is None:
        limits = {}
    elif not isinstance(limits, dict):
        raise BadTask(TASK_LIMITS_MESSAGE)
    plan = _minutes(plan_minutes)
    cap = min(plan, TASK_TIME_CAP_MINUTES) if plan and plan > 0 else TASK_TIME_CAP_MINUTES
    given = _minutes(limits.get("time_minutes"))
    time = cap if given is None else min(given, TASK_TIME_CAP_MINUTES)
    return {**body, "limits": {**limits, "time_minutes": time}}


@router.post("/{project_id}/preview/tasks")
async def preview_start_task(request: Request, _json: Json, project: Owned) -> JSONResponse:
    session = request.app.state.previews.get(_key(request, project))
    plan_minutes = session.plan_minutes if session is not None else None
    try:
        body = clamp_task_body(await request.json(), plan_minutes)
    except BadTask as e:
        raise HTTPException(status_code=400, detail=str(e)) from None
    except ValueError:  # not JSON
        raise HTTPException(status_code=400, detail=TASK_BODY_MESSAGE) from None
    return await _proxy(request, project, "POST", "/v1/tasks", body, task=True)


@router.get("/{project_id}/preview/tasks")
async def preview_list_tasks(request: Request, project: Owned) -> JSONResponse:
    path = _with_query(request, "/v1/tasks")
    return await _proxy(request, project, "GET", path, task=True)


@router.get("/{project_id}/preview/tasks/{task_id}")
async def preview_get_task(task_id: AgentId, request: Request, project: Owned) -> JSONResponse:
    return await _proxy(request, project, "GET", f"/v1/tasks/{task_id}", task=True)


@router.get("/{project_id}/preview/tasks/{task_id}/items")
async def preview_task_items(task_id: AgentId, request: Request, project: Owned) -> JSONResponse:
    path = _with_query(request, f"/v1/tasks/{task_id}/items")
    return await _proxy(request, project, "GET", path, task=True)


@router.post("/{project_id}/preview/tasks/{task_id}/cancel")
async def preview_cancel_task(
    task_id: AgentId, request: Request, _json: Json, project: Owned
) -> JSONResponse:
    return await _proxy(request, project, "POST", f"/v1/tasks/{task_id}/cancel", task=True)


@router.get("/{project_id}/preview/tasks/{task_id}/events")
async def preview_task_events(task_id: AgentId, request: Request, project: Owned) -> Any:
    """The agent's event stream, relayed as it arrives and for as long as the agent keeps
    it open; the agent's stream closes when the client goes."""
    app = request.app
    session, key = await _open_session(request, project, task=True)
    headers = {"Authorization": f"Bearer {key}", "Accept": "text/event-stream"}
    last = request.headers.get("last-event-id", "")
    if last and len(last) <= LAST_EVENT_ID_MAX and last.isprintable():
        headers["Last-Event-ID"] = last
    client = agents._http(app, session.container)  # the native router for a native agent
    try:
        url = f"{await app.state.target.url(session.container)}/v1/tasks/{task_id}/events"
        upstream = await client.send(
            client.build_request(
                "GET",
                url,
                headers=headers,
                timeout=httpx.Timeout(10.0, read=TASK_STREAM_READ_TIMEOUT_S),
            ),
            stream=True,
        )
    except httpx.TimeoutException:
        raise HTTPException(status_code=504, detail=TIMEOUT_MESSAGE) from None
    except (httpx.TransportError, RuntimeUnavailable):
        await stop_preview(app, project.id, session)
        raise HTTPException(status_code=409, detail=ENDED_MESSAGE) from None
    if upstream.status_code != 200:  # the agent's own answer (not found, ...), as JSON
        try:
            raw = await upstream.aread()
        except httpx.HTTPError:
            raw = b""
        finally:
            await upstream.aclose()
        if upstream.status_code in (401, 403):
            log.warning("preview agent of %s refused its key", project.id)
            raise HTTPException(status_code=502, detail=REJECTED_MESSAGE)
        try:
            content = json.loads(raw)
        except ValueError:
            raise HTTPException(status_code=502, detail=UNREADABLE_MESSAGE) from None
        if _hides_secret(raw.decode(errors="replace"), session, key):
            raise HTTPException(status_code=502, detail=HIDDEN_MESSAGE)
        return JSONResponse(_seen(request, content), status_code=upstream.status_code)

    secrets_ = [x.encode() for x in (key, session.model_token) if x]
    redact = _redaction(request)

    def shown(data: bytes) -> bytes:
        """Whole lines with the spending refusals read as the person reads them."""
        if redact is None:
            return data
        return (redact(data.decode(errors="replace")) or "").encode()

    async def lines(chunks: AsyncIterator[bytes]) -> AsyncIterator[bytes]:
        """A redacted stream, passed on in whole lines (a refusal is never split)."""
        if redact is None:
            async for chunk in chunks:
                yield chunk
            return
        partial = b""
        async for chunk in chunks:
            partial += chunk
            end = partial.rfind(b"\n") + 1
            if end:
                yield shown(partial[:end])
                partial = partial[end:]
        if partial:
            yield shown(partial)

    async def relay() -> AsyncIterator[bytes]:
        held = b""  # a tail that could be the start of a secret, held until we know
        touched = time.monotonic()
        try:
            async for chunk in lines(upstream.aiter_raw()):
                data = held + chunk
                if any(x in data for x in secrets_):
                    log.warning(
                        "preview agent of %s echoed a session secret; stream cut", project.id
                    )
                    return
                cut = len(data) - _secret_prefix_len(data, secrets_)
                held = data[cut:]
                if cut:
                    yield data[:cut]
                if time.monotonic() - touched >= SSE_IDLE_TOUCH_S:  # a watched task isn't idle
                    touched = time.monotonic()
                    await _touch(app, session.key, _now())
            if held:
                yield held
        except httpx.HTTPError:
            return  # the agent went away: the stream just ends
        finally:
            await asyncio.shield(upstream.aclose())

    return _ClosingStream(
        relay(),
        upstream,
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _secret_prefix_len(data: bytes, secrets_: list[bytes]) -> int:
    """How many bytes at the end of `data` could be the start of a secret (so the rest of
    it may arrive in the next chunk)."""
    longest = 0
    for secret in secrets_:
        for n in range(min(len(secret) - 1, len(data)), longest, -1):
            if data.endswith(secret[:n]):
                longest = n
                break
    return longest


class _ClosingStream(StreamingResponse):
    """A streamed reply that closes the agent's stream however it ends, even when the
    client goes before the first chunk is read."""

    def __init__(self, content: Any, upstream: httpx.Response, **kw: Any) -> None:
        super().__init__(content, **kw)
        self._upstream = upstream

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            await asyncio.shield(self._upstream.aclose())


async def restart_preview(app: FastAPI, project_id: str, session: PreviewSession) -> None:
    """The Try tab's "Simulate a restart". A native task session: each of its running tasks restarts from
    its checkpoint (`durable.restart_task`, in the background: no step runs twice); the
    session, its keys and its token stay. Raises `RestartFailed` when DBOS can't take the
    restarts (the tasks carry on; the session stays). A container session (kept until plan
    3): kill the agent and run it again with the same image, env and volume; a failed
    restart ends the session."""
    async with _lock(app, session.key):
        if app.state.previews.get(session.key) is not session:
            raise _Gone
        if is_native(session.container):  # its tasks restart; a chat or io session's: nothing
            scope = parse(session.container)
            if session.task and scope is not None:
                try:
                    await task_durable.restart_scope(app, scope)
                except Exception as e:
                    log.exception("could not restart the test session's tasks")
                    raise RestartFailed from e
            return
        try:
            await app.state.target.remove(session.container)
            await agents.run_image(
                app,
                session.container,
                session.tag,
                session.env,
                agents.labels(session.owner_id, project_id),
                "preview",
                volumes=session.volumes,
            )
            await agents.wait_healthy(app, session.container, HEALTH_TIMEOUT_S)
        except BaseException:
            await _shielded(_stop_locked(app, session.key, session))
            raise


class _Gone(Exception):
    pass


RESTART_FAILED_MESSAGE = "Zerolag couldn't restart your agent's tasks — try again in a minute."


class RestartFailed(Exception):
    pass


@router.post("/{project_id}/preview/restart")
async def restart(request: Request, _json: Json, project: Owned) -> dict[str, Any]:
    session, _key = await _open_session(request, project, task=True)
    try:
        await restart_preview(request.app, project.id, session)
    except _Gone:
        raise HTTPException(status_code=409, detail=ENDED_MESSAGE) from None
    except RestartFailed:
        raise HTTPException(status_code=503, detail=RESTART_FAILED_MESSAGE) from None
    except (RuntimeUnavailable, RunFailed) as e:
        raise HTTPException(status_code=503, detail=str(e)) from None
    except agents.AgentDidNotStart as e:
        log.warning("preview of %s didn't come back: %s", project.id, e)
        raise HTTPException(status_code=502, detail=DID_NOT_START_MESSAGE) from None
    return _state("running", session)
