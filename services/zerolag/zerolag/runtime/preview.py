"""Preview containers for the Test tab, and the preview API.

A preview runs the project's latest ready build as `zl-preview-<slug or project id>`. Its
`AGENT_API_KEY` is made per session and held in memory only (`app.state.preview_keys`):
Zerolag calls the agent server-side with it, so it never reaches the browser or the
database. Its model token is a `preview` token, which the gateway refuses after 15
minutes, so a session is capped at 15 minutes (then the person starts again). A reaper
stops sessions past that cap or idle for 30 minutes, every 60 seconds.

Assumes a single API process (sessions live in this process's memory); on startup every
preview container is removed, since no session survives a restart.
"""

import asyncio
import contextlib
import logging
import secrets
from collections.abc import Coroutine
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

import httpx
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi import Path as PathParam
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, StringConstraints
from sqlalchemy import select, update

from zerolag.builder.models import Project
from zerolag.builder.routes import Json
from zerolag.proxy.tokens import PREVIEW_TOKEN_TTL, ModelToken, issue_token
from zerolag.runtime import agents
from zerolag.runtime.models import AgentRuntime
from zerolag.runtime.target import (
    BuildFailed,
    NameConflict,
    RunFailed,
    RuntimeUnavailable,
    container_name,
)
from zerolag.scoped import OwnerScope, owner_scope

log = logging.getLogger(__name__)

SESSION_LIMIT = PREVIEW_TOKEN_TTL  # the model token's lifetime caps the session
IDLE_LIMIT = timedelta(minutes=30)
REAP_INTERVAL_S = 60.0
HEALTH_TIMEOUT_S = 60.0
SHUTDOWN_TIMEOUT_S = 20.0
TOKEN_NAME = "Test session"
INPUT_MAX = 100_000

NOT_READY_MESSAGE = "Build and test the agent before trying it."
NOT_STARTED_MESSAGE = "Start a test session first."
ENDED_MESSAGE = "Your test session ended — start again."
DID_NOT_START_MESSAGE = "Your agent didn't start — try again."
IMAGE_FAILED_MESSAGE = "Zerolag couldn't build your agent's image — try again."
TIMEOUT_MESSAGE = "Your agent didn't answer in time."
UNREADABLE_MESSAGE = "Your agent sent a reply Zerolag couldn't read."


@dataclass
class PreviewSession:
    container: str
    token_id: str
    build_id: str
    started_at: datetime
    expires_at: datetime


class _NotReady(Exception):
    pass


def init_state(app: FastAPI) -> None:
    app.state.preview_keys = {}  # project id -> the session's AGENT_API_KEY (memory only)
    app.state.previews = {}  # project id -> PreviewSession
    app.state.preview_starts = {}  # project id -> the start in flight
    app.state.preview_reaper = None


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


async def _start(app: FastAPI, project_id: str) -> PreviewSession:
    target = app.state.target
    async with app.state.sessionmaker() as s:
        project = await s.get(Project, project_id)
        build = await agents.latest_ready_build(s, project_id)
        if project is None or project.status != "ready" or build is None:
            raise _NotReady
        current = _live(app, project_id, _now())
        if (
            current is not None
            and current.build_id == build.id
            and await target.status(current.container) == "running"
        ):
            return current
        if project_id in app.state.previews:  # expired, stopped or an older build
            await stop_preview(app, project_id)
        runtime = await agents.runtime_for(s, project)
        ref = runtime.slug or project.id
        name = container_name("preview", ref)
        owner_id, build_id = project.owner_id, build.id
        model = await agents.model_of(s, build)
        await s.commit()

        tag = await agents.ensure_image(app, ref, build_id)
        # The token is issued after the image build, so the session gets its full lifetime.
        plaintext, token = await issue_token(s, owner_id, "preview", TOKEN_NAME)
        await s.commit()
        started = token.created_at
        session = PreviewSession(name, token.id, build_id, started, started + SESSION_LIMIT)
        key = secrets.token_urlsafe(32)
        app.state.previews[project_id] = session
        app.state.preview_keys[project_id] = key
        try:
            env = agents.agent_env(app, model, plaintext, key)
            await target.run(name, tag, env, agents.labels(owner_id, project_id), "preview")
            await agents.wait_healthy(app, name, HEALTH_TIMEOUT_S)
            await s.execute(
                update(AgentRuntime)
                .where(AgentRuntime.project_id == project_id)
                .values(
                    preview_container=name, preview_started_at=started, preview_last_used_at=started
                )
            )
            await s.commit()
        except BaseException:
            await _shielded(stop_preview(app, project_id))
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


async def ensure_preview(app: FastAPI, project_id: str) -> PreviewSession:
    """Start the project's preview, or join the start in flight, or return the running one.
    The start runs in its own task, so a dropped request doesn't abandon it half-way."""
    starts: dict[str, asyncio.Task[PreviewSession]] = app.state.preview_starts
    task = starts.get(project_id)
    if task is None:
        task = asyncio.create_task(_start(app, project_id))
        starts[project_id] = task
        task.add_done_callback(lambda _t: starts.pop(project_id, None))
        task.add_done_callback(_retrieve)
    return await asyncio.shield(task)


async def stop_preview(app: FastAPI, project_id: str) -> None:
    """Remove the container, revoke its model token and forget its key. Never raises for a
    container or token that is already gone."""
    session: PreviewSession | None = app.state.previews.pop(project_id, None)
    app.state.preview_keys.pop(project_id, None)
    async with app.state.sessionmaker() as s:
        runtime = await s.scalar(select(AgentRuntime).where(AgentRuntime.project_id == project_id))
        name = session.container if session else (runtime.preview_container if runtime else None)
        if name:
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


async def reap(app: FastAPI, now: datetime | None = None) -> None:
    """Stop sessions past their 15-minute cap or idle for 30 minutes, and preview records
    this process has no session for."""
    now = now or _now()
    due = {pid for pid, sess in app.state.previews.items() if now >= sess.expires_at}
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
                or (started is not None and now - started >= SESSION_LIMIT)
            ):
                due.add(pid)
    for pid in due:
        if pid in app.state.preview_starts:  # a start owns it; it checks expiry itself
            continue
        try:
            await stop_preview(app, pid)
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
    container (only Zerolag-labelled ones), then start the reaper."""
    try:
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
    reaper: asyncio.Task[None] | None = app.state.preview_reaper
    if reaper is not None:
        reaper.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await reaper
    try:
        async with asyncio.timeout(SHUTDOWN_TIMEOUT_S):
            for pid in list(app.state.previews):
                await stop_preview(app, pid)
    except Exception:
        log.exception("could not stop every preview on shutdown")


# --- routes ---------------------------------------------------------------------------------

router = APIRouter(prefix="/api/projects", tags=["preview"])

Scope = Annotated[OwnerScope, Depends(owner_scope)]
AgentId = Annotated[str, PathParam(pattern=r"^[A-Za-z0-9_-]{1,128}$")]
Text = Annotated[str, StringConstraints(min_length=1, max_length=INPUT_MAX)]


async def _owned(project_id: str, scope: Scope) -> Project:
    """Resolved before the body is validated, so another person's project is a 404 first."""
    project = await scope.get(Project, project_id)
    await scope.db.commit()  # hold no connection while the agent starts or answers
    return project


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
        session = await ensure_preview(request.app, project.id)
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
    return _state("running", session) if session else _state("stopped")


@router.delete("/{project_id}/preview")
async def end_preview(request: Request, _json: Json, project: Owned) -> dict[str, Any]:
    starting = request.app.state.preview_starts.get(project.id)
    if starting is not None:  # let the start finish (or fail), then stop it
        with contextlib.suppress(Exception):
            await asyncio.shield(starting)
    await stop_preview(request.app, project.id)
    return _state("stopped")


async def _proxy(
    request: Request, project: Project, method: str, path: str, body: Any = None
) -> JSONResponse:
    app = request.app
    session: PreviewSession | None = app.state.previews.get(project.id)
    key: str | None = app.state.preview_keys.get(project.id)
    if session is None or key is None:
        raise HTTPException(status_code=409, detail=NOT_STARTED_MESSAGE)
    now = _now()
    if now >= session.expires_at:
        await stop_preview(app, project.id)
        raise HTTPException(status_code=409, detail=ENDED_MESSAGE)
    async with app.state.sessionmaker() as s:  # a short session: none held during the call
        await s.execute(
            update(AgentRuntime)
            .where(AgentRuntime.project_id == project.id)
            .values(preview_last_used_at=now)
        )
        await s.commit()
    try:
        r = await agents.call_agent(app, session.container, key, method, path, body)
    except httpx.TimeoutException:
        raise HTTPException(status_code=504, detail=TIMEOUT_MESSAGE) from None
    except (httpx.TransportError, RuntimeUnavailable):
        await stop_preview(app, project.id)  # the container is gone
        raise HTTPException(status_code=409, detail=ENDED_MESSAGE) from None
    try:
        content = r.json()
    except ValueError:
        raise HTTPException(status_code=502, detail=UNREADABLE_MESSAGE) from None
    return JSONResponse(content, status_code=r.status_code)  # the agent's JSON, as is


@router.post("/{project_id}/preview/runs")
async def preview_run(request: Request, _json: Json, project: Owned, body: RunBody) -> JSONResponse:
    return await _proxy(request, project, "POST", "/v1/runs", {"input": body.input})


@router.get("/{project_id}/preview/runs/{run_id}")
async def preview_get_run(run_id: AgentId, request: Request, project: Owned) -> JSONResponse:
    return await _proxy(request, project, "GET", f"/v1/runs/{run_id}")


@router.post("/{project_id}/preview/conversations")
async def preview_conversation(request: Request, _json: Json, project: Owned) -> JSONResponse:
    return await _proxy(request, project, "POST", "/v1/conversations")


@router.post("/{project_id}/preview/conversations/{conversation_id}/messages")
async def preview_message(
    conversation_id: AgentId, request: Request, _json: Json, project: Owned, body: MessageBody
) -> JSONResponse:
    path = f"/v1/conversations/{conversation_id}/messages"
    return await _proxy(request, project, "POST", path, {"message": body.message})
