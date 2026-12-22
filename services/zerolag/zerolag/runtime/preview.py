"""Test sessions for the Try tab, and the preview API.

A chat or io agent's session runs inside Zerolag: no image, no container. The native router
serves it at its `preview` scope, `AgentScope(project, "preview", session=<token id>)`, whose
name is the session's `container`; its runs, conversations and memories are rows of that
scope, removed when the session ends (and, for sessions of an earlier process, on startup).
Agents need ZEROLAG_SECRET_KEY, so a session is refused without it, as a deploy is.

A long-running (`task`) agent's preview runs the project's latest ready build as
`zl-preview-<slug or project id>`. A session's
`AGENT_API_KEY` is made per session and held in memory only (`app.state.preview_keys`):
Zerolag calls the agent server-side with it, so it never reaches the browser or the
database. Its model token is a `preview` token, which the gateway refuses after 15
minutes (35 for a `task` agent's long-running token), so a session is capped at that (then
the person starts again). A reaper stops sessions past that cap or idle for 30 minutes,
every 60 seconds.

A `task` agent's preview also gets a data volume (`zl-pdata-<slug or project id>`),
so "Simulate a restart" can run the same agent again over the same tasks and checkpoints.

A preview is one per agent and shared by whoever tries it (the owner in the Studio, a
collaborator, the owner's personal token): its session is charged to whoever started it (its
model token carries that token, or none), until it ends and the next message starts a new one.

Assumes a single API process (sessions live in this process's memory); on startup every
preview container is removed, since no session survives a restart.
"""

import asyncio
import contextlib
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
from sqlalchemy import select, update

from zerolag.agents import config as agent_config
from zerolag.agents import router as native_router
from zerolag.agents import store
from zerolag.agents.scope import AgentScope, is_native, parse
from zerolag.builder.models import Project
from zerolag.builder.routes import Json
from zerolag.generate.models import Build
from zerolag.proxy.limits import for_collaborator, json_for_collaborator
from zerolag.proxy.tokens import PREVIEW_TOKEN_TTL, ModelToken, issue_token, token_ttl
from zerolag.runtime import agents
from zerolag.runtime.deploy import check_secret_key
from zerolag.runtime.models import AgentRuntime
from zerolag.runtime.target import (
    AGENT_DATA,
    BuildFailed,
    NameConflict,
    RunFailed,
    RuntimeUnavailable,
    container_name,
    preview_volume_name,
)
from zerolag.sharing.access import Agent, payer_id_of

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
TAKEN_MESSAGE = "Someone else is starting a test session of this agent. Try again in a moment."
NOT_A_TASK_MESSAGE = "This agent doesn't run long tasks, so there is nothing to show here."
TASK_BODY_MESSAGE = "Send the task as a JSON object."
TASK_LIMITS_MESSAGE = "The task's limits must be a JSON object."


@dataclass(eq=False)
class PreviewSession:
    """One test session. Compared by identity: a stale request holding an older session
    can never stop a newer one of the same project (they share a container name)."""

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
    # Whose account the session's token spends on: the owner's, or the co-editor who
    # started it ("" means the owner's). Only that person's requests use the session.
    payer_id: str = ""

    @property
    def payer(self) -> str:
        return self.payer_id or self.owner_id


class _NotReady(Exception):
    pass


class _TooMany(Exception):
    pass


class _Taken(Exception):
    """Someone else's start of this project's test session keeps going first."""


# `expected` for stop_preview: ANY stops whatever runs; None only a record with no session.
ANY: Any = object()


def init_state(app: FastAPI) -> None:
    app.state.preview_keys = {}  # project id -> the session's AGENT_API_KEY (memory only)
    app.state.previews = {}  # project id -> PreviewSession
    app.state.preview_starts = {}  # project id -> the start in flight
    app.state.preview_start_owners = {}  # project id -> payer, while its start is in flight
    app.state.preview_locks = {}  # project id -> lock serialising its start and stop
    app.state.preview_reaper = None


def _lock(app: FastAPI, project_id: str) -> asyncio.Lock:
    locks: dict[str, asyncio.Lock] = app.state.preview_locks
    if project_id not in locks:
        locks[project_id] = asyncio.Lock()
    return locks[project_id]


def _now() -> datetime:
    return datetime.now(UTC)


def _iso(dt: datetime | None) -> str | None:
    return dt.astimezone(UTC).isoformat().replace("+00:00", "Z") if dt else None


def _live(app: FastAPI, project_id: str, now: datetime) -> PreviewSession | None:
    session = app.state.previews.get(project_id)
    if session is None or project_id not in app.state.preview_keys or now >= session.expires_at:
        return None
    return session


# --- start / stop / reap --------------------------------------------------------------------


async def _start(app: FastAPI, project_id: str, payer_id: str | None = None) -> PreviewSession:
    async with _lock(app, project_id):
        return await _start_locked(app, project_id, payer_id)


async def _start_locked(
    app: FastAPI, project_id: str, payer_id: str | None = None
) -> PreviewSession:
    """`payer_id`: the co-editor starting it (the session's token is theirs); None: the
    owner. A live session of someone else's is replaced: nobody spends on another's token."""
    target = app.state.target
    async with app.state.sessionmaker() as s:
        project = await s.get(Project, project_id)
        build = await agents.current_build(s, project_id)
        if project is None or project.status != "ready" or build is None:
            raise _NotReady
        runtime = await agents.runtime_for(s, project)
        ref = runtime.slug or project.id
        owner_id, build_id, runtime_id = project.owner_id, build.id, runtime.id
        payer = payer_id or owner_id
        model = await agents.model_of(s, build)
        tools = await agents.tools_of(s, build)
        task = await agents.task_of(s, build)
        plan = await agents.plan_of(s, build)
        native = agent_config.is_native_template(str(plan.get("template") or ""))
        await s.commit()  # no connection held from here while the agent starts

    current = _live(app, project_id, _now())
    if (
        current is not None
        and current.build_id == build_id
        and current.payer == payer
        and await target.status(current.container) == "running"
    ):
        return current
    if native:  # a session's secrets stay in memory, but agents need the key (as a deploy)
        check_secret_key(app.state.settings)
    if (old := app.state.previews.get(project_id)) is not None:  # expired, gone or older
        await _stop_locked(app, project_id, old)

    if native:
        return await _start_native(app, project_id, owner_id, payer, build_id, runtime_id, tools)
    name = container_name("preview", ref)
    tag = await agents.ensure_image(app, ref, build_id)
    if task:  # a new session starts with no data: only a restart keeps the volume
        await target.remove(name)
        await target.remove_volume(preview_volume_name(ref))
    async with app.state.sessionmaker() as s:
        # Issued after the image build, so the session gets the token's full lifetime.
        plaintext, token = await issue_token(
            s,
            payer,
            "preview",
            TOKEN_NAME,
            # a co-editor's token carries the project: the agent's knowledge resolves through
            # their edit share, and the owner's runtime counts only the owner's spend
            agent_id=runtime_id if payer == owner_id else project_id,
            tools=tools,
            max_tool_calls=agents.tool_call_limit(task) if task else None,
            long_running=task is not None,
        )
        await s.commit()
    started = token.created_at
    lifetime = token_ttl("preview", long_running=task is not None) or SESSION_LIMIT
    volumes = {preview_volume_name(ref): AGENT_DATA} if task else {}
    session = PreviewSession(
        name, token.id, build_id, owner_id, started, started + lifetime, plaintext,
        task=task is not None, tag=tag, volumes=volumes,
        plan_minutes=plan_time_minutes(task) if task else None,
        payer_id="" if payer == owner_id else payer,
    )  # fmt: skip
    key = secrets.token_urlsafe(32)
    app.state.previews[project_id] = session
    app.state.preview_keys[project_id] = key
    try:
        env = agents.agent_env(app, model, plaintext, key)
        session.env = env
        await agents.run_image(
            app, name, tag, env, agents.labels(owner_id, project_id), "preview", volumes=volumes
        )
        await agents.wait_healthy(app, name, HEALTH_TIMEOUT_S)
        async with app.state.sessionmaker() as s:
            await s.execute(
                update(AgentRuntime)
                .where(AgentRuntime.project_id == project_id)
                .values(
                    preview_container=name, preview_started_at=started, preview_last_used_at=started
                )
            )
            await s.commit()
    except BaseException:
        await _shielded(_stop_locked(app, project_id, session))
        raise
    return session


async def _start_native(
    app: FastAPI,
    project_id: str,
    owner_id: str,
    payer: str,
    build_id: str,
    runtime_id: str,
    tools: list[str],
) -> PreviewSession:
    """A chat or io session, served by the native router: no image, no container. Its scope
    is named after its model token, so each session's rows are its own."""
    async with app.state.sessionmaker() as s:
        plaintext, token = await issue_token(
            s,
            payer,
            "preview",
            TOKEN_NAME,
            agent_id=runtime_id if payer == owner_id else project_id,  # as `_start_locked`
            tools=tools,
        )
        await s.commit()
    started = token.created_at
    lifetime = token_ttl("preview") or SESSION_LIMIT
    name = AgentScope(project_id, "preview", session=token.id).name()
    session = PreviewSession(
        name, token.id, build_id, owner_id, started, started + lifetime, plaintext,
        payer_id="" if payer == owner_id else payer,
    )  # fmt: skip
    app.state.previews[project_id] = session
    app.state.preview_keys[project_id] = secrets.token_urlsafe(32)
    try:
        async with app.state.sessionmaker() as s:
            await s.execute(
                update(AgentRuntime)
                .where(AgentRuntime.project_id == project_id)
                .values(
                    preview_container=name, preview_started_at=started, preview_last_used_at=started
                )
            )
            await s.commit()
    except BaseException:
        await _shielded(_stop_locked(app, project_id, session))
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


def _sessions_of(app: FastAPI, owner_id: str, besides: str) -> int:
    """The other live or starting sessions spending on this person's account (`owner_id`)."""
    now = _now()
    live = {
        pid
        for pid, sess in app.state.previews.items()
        if sess.payer == owner_id and _live(app, pid, now) is not None
    }
    starting = {p for p, o in app.state.preview_start_owners.items() if o == owner_id}
    return len((live | starting) - {besides})


async def ensure_preview(
    app: FastAPI, project_id: str, owner_id: str, payer_id: str | None = None
) -> PreviewSession:
    """Start the project's preview, or join the start in flight, or return the running one.
    The start runs in its own task, so a dropped request doesn't abandon it half-way.
    `payer_id`: the co-editor starting it (None: the owner); a session or start of someone
    else's is replaced by theirs. Raises `_TooMany` when that person already has
    MAX_SESSIONS other sessions, or `_Taken` when another person's start keeps winning."""
    payer = payer_id or owner_id
    starts: dict[str, asyncio.Task[PreviewSession]] = app.state.preview_starts
    for _ in range(2):  # a start in flight for someone else: wait for it, then replace it
        task = starts.get(project_id)
        if task is None:
            # No await between the count and registering the start: the cap can't be raced.
            if _sessions_of(app, payer, project_id) >= MAX_SESSIONS:
                raise _TooMany
            task = asyncio.create_task(_start(app, project_id, payer_id))
            starts[project_id] = task
            app.state.preview_start_owners[project_id] = payer

            def done(_t: "asyncio.Task[Any]", task=task) -> None:
                if starts.get(project_id) is task:
                    starts.pop(project_id, None)
                    app.state.preview_start_owners.pop(project_id, None)

            task.add_done_callback(done)
            task.add_done_callback(_retrieve)
        session = await asyncio.shield(task)
        if session.payer == payer:
            return session
    raise _Taken


async def stop_preview(app: FastAPI, project_id: str, expected: Any = ANY) -> None:
    """Remove the container, revoke its model token and forget its key.

    `expected` is the session the caller saw: when the project's current session is not
    that one (a newer session started since), nothing is stopped. ANY stops whatever runs;
    None stops only a stale record with no session in memory."""
    async with _lock(app, project_id):
        await _stop_locked(app, project_id, expected)


async def _stop_locked(app: FastAPI, project_id: str, expected: Any = ANY) -> None:
    if expected is not ANY and app.state.previews.get(project_id) is not expected:
        return
    session: PreviewSession | None = app.state.previews.pop(project_id, None)
    app.state.preview_keys.pop(project_id, None)
    async with app.state.sessionmaker() as s:
        runtime = await s.scalar(select(AgentRuntime).where(AgentRuntime.project_id == project_id))
        name = session.container if session else (runtime.preview_container if runtime else None)
        await s.commit()  # no connection held while the container is removed
        scope = parse(name) if name else None
        if name and scope is not None:  # a chat or io session: its agent app and rows go
            try:
                await native_router.forget(app, name)
                await store.delete_scope(app.state.sessionmaker, scope)
            except Exception:
                log.exception("could not remove the test session %s", name)
        elif name:
            try:
                await app.state.target.remove(name)
            except RuntimeUnavailable:
                pass
            except Exception:
                log.exception("could not remove preview container %s", name)
        if session is not None:
            token = await s.get(ModelToken, session.token_id)
            if token is not None and token.revoked_at is None:
                token.revoked_at = _now()
        if runtime is not None:
            runtime.preview_container = None
            runtime.preview_started_at = None
            runtime.preview_last_used_at = None
        await s.commit()


def _limit_of(app: FastAPI, project_id: str) -> timedelta:
    """How long this project's session may last (a task agent's token lives longer)."""
    session = app.state.previews.get(project_id)
    return session.expires_at - session.started_at if session else SESSION_LIMIT


async def reap(app: FastAPI, now: datetime | None = None) -> None:
    """Stop sessions past their 15-minute cap or idle for 30 minutes, and preview records
    this process has no session for. Each stop names the session it saw, so a session
    started meanwhile is left alone."""
    now = now or _now()
    due: dict[str, PreviewSession | None] = {
        pid: sess for pid, sess in app.state.previews.items() if now >= sess.expires_at
    }
    async with app.state.sessionmaker() as s:
        rows = await s.execute(
            select(
                AgentRuntime.project_id,
                AgentRuntime.preview_started_at,
                AgentRuntime.preview_last_used_at,
            ).where(AgentRuntime.preview_container.is_not(None))
        )
        for pid, started, used in rows.all():
            last = used or started
            if (
                pid not in app.state.previews
                or (last is not None and now - last >= IDLE_LIMIT)
                or (started is not None and now - started >= _limit_of(app, pid))
            ):
                due.setdefault(pid, app.state.previews.get(pid))
    for pid, seen in due.items():
        if pid in app.state.preview_starts:  # a start owns it; it checks expiry itself
            continue
        try:
            await stop_preview(app, pid, seen)
        except Exception:
            log.exception("could not stop the preview of %s", pid)


async def _reap_forever(app: FastAPI) -> None:
    while True:
        await asyncio.sleep(REAP_INTERVAL_S)
        try:
            await reap(app)
        except Exception:
            log.exception("the preview reaper failed")


async def startup(app: FastAPI) -> None:
    """No session survives a restart: clear preview records and remove every preview
    container (only Zerolag-labelled ones) and every chat or io session's rows, then start
    the reaper."""
    try:
        await store.delete_env(app.state.sessionmaker, "preview")
        async with app.state.sessionmaker() as s:
            await s.execute(
                update(AgentRuntime)
                .where(AgentRuntime.preview_container.is_not(None))
                .values(preview_container=None, preview_started_at=None, preview_last_used_at=None)
            )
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
            for pid in list(app.state.previews):
                await stop_preview(app, pid)
    except Exception:
        log.exception("could not stop every preview on shutdown")


# --- routes ---------------------------------------------------------------------------------

router = APIRouter(prefix="/api/projects", tags=["preview"])

AgentId = Annotated[str, PathParam(pattern=r"^[A-Za-z0-9_-]{1,128}$")]
Text = Annotated[str, StringConstraints(min_length=1, max_length=INPUT_MAX)]


async def _owned(request: Request, access: Agent) -> Project:
    """The owner or a collaborator (who acts as the owner). Resolved before the body is
    validated, so a stranger's project is a 404 first. A collaborator's replies hide the
    owner's spending refusals (`_seen`)."""
    request.state.collaborator = access.role != "owner"  # a co-editor or a collaborator
    # whose account the person's test session spends on: a co-editor's own, else the owner's
    request.state.payer = payer_id_of(access) or access.project.owner_id
    await access.scope.db.commit()  # hold no connection while the agent starts or answers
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
            request.app, project.id, project.owner_id, _payer(request, project) or None
        )
    except _Taken:
        raise HTTPException(status_code=409, detail=TAKEN_MESSAGE) from None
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
    if project.id in request.app.state.preview_starts:
        return _state("starting")
    session = _live(request.app, project.id, _now())
    if session is not None and session.payer != _payer(request, project):
        session = None  # someone else's session: theirs to use, never this person's
    return _state("running", session) if session else _state("stopped")


@router.delete("/{project_id}/preview")
async def end_preview(request: Request, _json: Json, project: Owned) -> dict[str, Any]:
    starting = request.app.state.preview_starts.get(project.id)
    if starting is not None:  # let the start finish (or fail), then stop it
        with contextlib.suppress(Exception):
            await asyncio.shield(starting)
    await stop_preview(request.app, project.id)
    return _state("stopped")


async def _open_session(
    request: Request, project: Project, *, task: bool = False
) -> tuple[PreviewSession, str]:
    """The project's live session and its key, counted as used. `task`: the agent must be
    a long-running one (404 with a sentence when it isn't)."""
    app = request.app
    session: PreviewSession | None = app.state.previews.get(project.id)
    key: str | None = app.state.preview_keys.get(project.id)
    if session is None or key is None or session.payer != _payer(request, project):
        # another person's session spends on their account: this person starts their own
        raise HTTPException(status_code=409, detail=NOT_STARTED_MESSAGE)
    now = _now()
    if now >= session.expires_at:
        await stop_preview(app, project.id, session)
        raise HTTPException(status_code=409, detail=ENDED_MESSAGE)
    if task and not session.task:
        raise HTTPException(status_code=404, detail=NOT_A_TASK_MESSAGE)
    await _touch(app, project.id, now)
    return session, key


async def _touch(app: FastAPI, project_id: str, now: datetime) -> None:
    async with app.state.sessionmaker() as s:  # a short session: none held during the call
        await s.execute(
            update(AgentRuntime)
            .where(AgentRuntime.project_id == project_id)
            .values(preview_last_used_at=now)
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
    """Whose account this person's test session spends on (`_owned`)."""
    return getattr(request.state, "payer", None) or project.owner_id


def _collaborator(request: Request) -> bool:
    return bool(getattr(request.state, "collaborator", False))


def _seen(request: Request, content: Any) -> Any:
    """The agent's reply as the person sees it: a collaborator gets the owner's spending
    refusals (wrapped in the agent's own error sentence) as `OWNER_LIMIT_MESSAGE`."""
    return json_for_collaborator(content) if _collaborator(request) else content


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
    session = request.app.state.previews.get(project.id)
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
    client: httpx.AsyncClient = app.state.agent_http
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
    collaborator = _collaborator(request)

    def shown(data: bytes) -> bytes:
        """For a collaborator, whole lines with the owner's spending refusals hidden."""
        if not collaborator:
            return data
        return (for_collaborator(data.decode(errors="replace")) or "").encode()

    async def lines(chunks: AsyncIterator[bytes]) -> AsyncIterator[bytes]:
        """A collaborator's stream, passed on in whole lines (a refusal is never split)."""
        if not collaborator:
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
                    await _touch(app, project.id, _now())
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
    """Kill the agent and run it again with the same image, env and volume: the session,
    its keys and its token stay. A failed restart ends the session."""
    async with _lock(app, project_id):
        if app.state.previews.get(project_id) is not session:
            raise _Gone
        if is_native(session.container):  # a chat or io session: nothing to restart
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
            await _shielded(_stop_locked(app, project_id, session))
            raise


class _Gone(Exception):
    pass


@router.post("/{project_id}/preview/restart")
async def restart(request: Request, _json: Json, project: Owned) -> dict[str, Any]:
    session, _key = await _open_session(request, project, task=True)
    try:
        await restart_preview(request.app, project.id, session)
    except _Gone:
        raise HTTPException(status_code=409, detail=ENDED_MESSAGE) from None
    except (RuntimeUnavailable, RunFailed) as e:
        raise HTTPException(status_code=503, detail=str(e)) from None
    except agents.AgentDidNotStart as e:
        log.warning("preview of %s didn't come back: %s", project.id, e)
        raise HTTPException(status_code=502, detail=DID_NOT_START_MESSAGE) from None
    return _state("running", session)
