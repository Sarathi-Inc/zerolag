"""Deploying an agent: a long-running `zl-deployed-<slug>` container, reached publicly
through `/agents/<slug>/…` (see `proxy.py`), plus the package as a zip.

Secrets: the agent's `AGENT_API_KEY` is shown to the person once, when it is made (first
deploy, or `rotateKey`), and only its hash is stored. Its `agent` model token is stored
hashed too. A redeploy keeps both by reading them back from the running container's
environment (checked against the stored hashes); when that container is gone, new ones are
made (and the new key is shown). Undeploy removes the container and revokes the token, so
the next deploy makes a new key.

Assumes a single API process, like previews: the per-project lock lives in memory.
"""

import asyncio
import contextlib
import io
import logging
import secrets
import zipfile
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, FastAPI, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from zerolag.builder.models import Project
from zerolag.builder.routes import Json
from zerolag.proxy.tokens import ModelToken, hash_token, issue_token
from zerolag.runtime import agents, images, proxy
from zerolag.runtime.models import AgentRuntime, slugify
from zerolag.runtime.target import (
    BuildFailed,
    NameConflict,
    RunFailed,
    RuntimeUnavailable,
    container_name,
)
from zerolag.scoped import OwnerScope, owner_scope

log = logging.getLogger(__name__)

HEALTH_TIMEOUT_S = 60.0
TOKEN_NAME = "Deployed agent"
AGENT_KEY_PREFIX = "zla_"  # recognisable (and secret-scannable) deployed agent keys
SLUG_ATTEMPTS = 5

NOT_READY_MESSAGE = "Build and test the agent before deploying it."
BUSY_MESSAGE = "Zerolag is already deploying this agent."
DID_NOT_START_MESSAGE = "Your agent didn't start — deploy again."
IMAGE_FAILED_MESSAGE = "Zerolag couldn't build your agent's image — try again."
STOPPED_MESSAGE = "The agent stopped — deploy again."
NO_PACKAGE_MESSAGE = "Build the agent before downloading it."


class _NotReady(Exception):
    pass


def init_state(app: FastAPI) -> None:
    app.state.deploys = {}  # project id -> the deploy or undeploy in flight
    proxy.init_state(app)


async def shutdown(app: FastAPI) -> None:
    """Deployed containers keep running; only the public proxy's client is closed."""
    await proxy.shutdown(app)


def _failure_message(error: BaseException) -> str:
    """What the person sees for a failed deploy: the cause when it is known."""
    if isinstance(error, agents.AgentDidNotStart):
        return DID_NOT_START_MESSAGE
    if isinstance(error, BuildFailed):
        return IMAGE_FAILED_MESSAGE
    if isinstance(error, RuntimeUnavailable | RunFailed):
        return str(error)
    return STOPPED_MESSAGE


def _now() -> datetime:
    return datetime.now(UTC)


def _iso(dt: datetime | None) -> str | None:
    return dt.astimezone(UTC).isoformat().replace("+00:00", "Z") if dt else None


def endpoints(app: FastAPI, slug: str) -> dict[str, str]:
    base = app.state.settings.agent_public_url(slug)
    return {
        "rest": f"{base}/v1/runs",
        "mcp": f"{base}/mcp",
        "a2aCard": f"{base}/.well-known/agent-card.json",
        "a2a": f"{base}/a2a",
    }


def _view(app: FastAPI, runtime: AgentRuntime | None, api_key: str | None = None) -> dict:
    if runtime is None:
        return {
            "slug": None,
            "status": "none",
            "endpoints": None,
            "deployedAt": None,
            "error": None,
        }
    out: dict[str, Any] = {
        "slug": runtime.slug,
        "status": runtime.deployed_status,
        "endpoints": endpoints(app, runtime.slug) if runtime.slug else None,
        "deployedAt": _iso(runtime.deployed_at),
        "error": runtime.last_error,
    }
    if api_key is not None:
        out["apiKey"] = api_key  # only when newly made: it is never shown again
    return out


# --- deploy / undeploy ----------------------------------------------------------------------


async def _assign_slug(app: FastAPI, project: Project) -> str:
    """Fix the project's slug at first deploy. Two first deploys can pick the same free
    slug at once; the loser hits the unique index and tries the next suffix."""
    for _ in range(SLUG_ATTEMPTS):
        async with app.state.sessionmaker() as s:
            runtime = await agents.runtime_for(s, project)
            if runtime.slug:
                await s.commit()
                return runtime.slug
            runtime.slug = slugify(project.title, await _taken_slugs(s))
            try:
                await s.commit()
            except IntegrityError:
                await s.rollback()
                continue
            return runtime.slug
    raise RuntimeError(f"could not find a free slug for {project.id}")


async def _taken_slugs(s: Any) -> set[str]:
    rows = await s.scalars(select(AgentRuntime.slug).where(AgentRuntime.slug.is_not(None)))
    return set(rows)


async def _deploy(
    app: FastAPI, project_id: str, rotate_key: bool
) -> tuple[AgentRuntime, str | None]:
    target = app.state.target
    async with app.state.sessionmaker() as s:
        project = await s.get(Project, project_id)
        build = await agents.latest_ready_build(s, project_id)
        if project is None or project.status != "ready" or build is None:
            raise _NotReady
        build_id, owner_id = build.id, project.owner_id
        model = await agents.model_of(s, build)
        s.expunge(project)
    slug = await _assign_slug(app, project)
    name = container_name("deployed", slug)

    async with app.state.sessionmaker() as s:
        runtime = await agents.runtime_for(s, project)
        runtime_id, key_hash, token_id = runtime.id, runtime.agent_key_hash, runtime.agent_token_id
        before = runtime.deployed_status
        runtime.deployed_status = "deploying"
        await s.commit()

    issued_token: str | None = None  # a token this deploy made, revoked if it fails
    try:
        tag = await agents.ensure_image(app, slug, build_id)
        old = await target.env(name) or {}

        key = old.get("AGENT_API_KEY", "")
        new_key = rotate_key or not key or key_hash is None or hash_token(key) != key_hash
        if new_key:
            key = AGENT_KEY_PREFIX + secrets.token_urlsafe(32)

        async with app.state.sessionmaker() as s:
            token = await s.get(ModelToken, token_id) if token_id else None
            plaintext = old.get("MODEL_API_KEY", "")
            if (
                token is None
                or token.revoked_at is not None
                or not plaintext
                or hash_token(plaintext) != token.token_hash
            ):
                plaintext, token = await issue_token(
                    s, owner_id, "agent", TOKEN_NAME, agent_id=runtime_id
                )
                issued_token = token.id
            await s.commit()
            new_token_id = token.id

        env = agents.agent_env(
            app, model, plaintext, key, public_url=app.state.settings.agent_public_url(slug)
        )
        # Same name: the target removes the previous container first (its image is kept).
        await target.run(name, tag, env, agents.labels(owner_id, project_id), "deployed")
        await agents.wait_healthy(app, name, HEALTH_TIMEOUT_S)
    except BaseException as e:
        await _shielded(_failed(app, project_id, name, issued_token, before, e))
        raise

    async with app.state.sessionmaker() as s:
        runtime = await s.get(AgentRuntime, runtime_id)
        assert runtime is not None
        if token_id and token_id != new_token_id:  # replaced: the old one is dead now
            old_token = await s.get(ModelToken, token_id)
            if old_token is not None and old_token.revoked_at is None:
                old_token.revoked_at = _now()
        runtime.deployed_build_id = build_id
        runtime.deployed_container = name
        runtime.deployed_status = "running"
        runtime.agent_key_hash = hash_token(key)
        runtime.agent_token_id = new_token_id
        runtime.deployed_at = _now()
        runtime.last_error = None
        await s.commit()
        await s.refresh(runtime)
        s.expunge(runtime)
    return runtime, key if new_key else None


async def _failed(
    app: FastAPI,
    project_id: str,
    name: str,
    issued_token: str | None,
    before: str,
    error: BaseException,
) -> None:
    """A deploy that failed before `run` left the old container as it was; one that failed
    after it leaves no working container, so it is removed and the record says so."""
    started = await _status(app, name)
    async with app.state.sessionmaker() as s:
        runtime = await s.scalar(select(AgentRuntime).where(AgentRuntime.project_id == project_id))
        if issued_token is not None:
            token = await s.get(ModelToken, issued_token)
            if (
                token is not None
                and token.revoked_at is None
                and (runtime is None or runtime.agent_token_id != issued_token)
            ):
                token.revoked_at = _now()
        if runtime is not None:
            if isinstance(error, agents.AgentDidNotStart):
                with contextlib.suppress(Exception):
                    await app.state.target.remove(name)
                runtime.deployed_status = "failed"
                runtime.deployed_container = name  # its address answers 503, not 404
                runtime.last_error = DID_NOT_START_MESSAGE
            elif started == "running" and before == "running":
                runtime.deployed_status = "running"  # the previous container still serves
            elif before in ("none", "stopped"):
                runtime.deployed_status = before
            else:
                runtime.deployed_status = "failed"
                runtime.deployed_container = name
                runtime.last_error = _failure_message(error)
        await s.commit()


async def _status(app: FastAPI, name: str) -> str:
    try:
        return await app.state.target.status(name)
    except Exception:  # noqa: BLE001 - only steers the failure record; unknown is "missing"
        return "missing"


async def _shielded(coro: Any) -> None:
    task = asyncio.ensure_future(coro)
    with contextlib.suppress(BaseException):
        await asyncio.shield(task)


async def _undeploy(app: FastAPI, project_id: str) -> AgentRuntime | None:
    async with app.state.sessionmaker() as s:
        runtime = await s.scalar(select(AgentRuntime).where(AgentRuntime.project_id == project_id))
        if runtime is None:
            return None
        if runtime.slug:
            await app.state.target.remove(container_name("deployed", runtime.slug))
        if runtime.agent_token_id:
            token = await s.get(ModelToken, runtime.agent_token_id)
            if token is not None and token.revoked_at is None:
                token.revoked_at = _now()
        if runtime.deployed_status != "none":
            runtime.deployed_status = "stopped"
        runtime.deployed_container = None
        runtime.agent_token_id = None
        runtime.agent_key_hash = None  # the key went with the container
        runtime.last_error = None
        await s.commit()
        await s.refresh(runtime)
        s.expunge(runtime)
        return runtime


def _retrieve(task: "asyncio.Task[Any]") -> None:
    if not task.cancelled():
        task.exception()


async def _exclusive(app: FastAPI, project_id: str, coro: Any) -> Any:
    """Run one deploy or undeploy per project at a time (a second one is refused, not
    queued), in its own task so a dropped request doesn't abandon it half-way."""
    running: dict[str, asyncio.Task[Any]] = app.state.deploys
    if project_id in running:
        coro.close()
        raise HTTPException(status_code=409, detail=BUSY_MESSAGE)
    task = asyncio.create_task(coro)
    running[project_id] = task
    task.add_done_callback(lambda _t: running.pop(project_id, None))
    task.add_done_callback(_retrieve)
    return await asyncio.shield(task)


async def startup(app: FastAPI) -> None:
    """Deployed containers keep running across restarts (`unless-stopped`). A record that
    says running whose container is gone becomes failed; a deploy cut short by the restart
    is settled by what its container is doing now."""
    try:
        async with app.state.sessionmaker() as s:
            rows = await s.scalars(
                select(AgentRuntime).where(
                    AgentRuntime.deployed_status.in_(("running", "deploying"))
                )
            )
            for runtime in rows:
                name = runtime.deployed_container or (
                    container_name("deployed", runtime.slug) if runtime.slug else None
                )
                status = await app.state.target.status(name) if name else "missing"
                if status == "missing":
                    runtime.deployed_status = "failed"
                    runtime.last_error = STOPPED_MESSAGE
                elif runtime.deployed_status == "deploying":
                    runtime.deployed_status = "running" if status == "running" else "failed"
                    if status != "running":
                        runtime.last_error = STOPPED_MESSAGE
            await s.commit()
    except RuntimeUnavailable:
        log.info("no Docker daemon: deployed agents aren't checked")
    except Exception:
        log.exception("could not check deployed agents")


# --- routes ---------------------------------------------------------------------------------

router = APIRouter(prefix="/api/projects", tags=["deploy"])

Scope = Annotated[OwnerScope, Depends(owner_scope)]


async def _owned(project_id: str, scope: Scope) -> Project:
    """Resolved before the body is validated, so another person's project is a 404 first."""
    project = await scope.get(Project, project_id)
    await scope.db.commit()  # hold no connection while the agent builds and starts
    return project


Owned = Annotated[Project, Depends(_owned)]


class DeployBody(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    rotate_key: bool = Field(default=False, alias="rotateKey")


@router.post("/{project_id}/deploy")
async def deploy_route(
    request: Request,
    _json: Json,
    project: Owned,
    body: Annotated[DeployBody | None, Body()] = None,
) -> dict[str, Any]:
    app = request.app
    if project.status != "ready":
        raise HTTPException(status_code=409, detail=NOT_READY_MESSAGE)
    rotate = bool(body and body.rotate_key)
    try:
        runtime, key = await _exclusive(app, project.id, _deploy(app, project.id, rotate))
    except _NotReady:
        raise HTTPException(status_code=409, detail=NOT_READY_MESSAGE) from None
    except RuntimeUnavailable as e:
        raise HTTPException(status_code=503, detail=str(e)) from None
    except NameConflict as e:
        raise HTTPException(status_code=409, detail=str(e)) from None
    except RunFailed as e:
        raise HTTPException(status_code=503, detail=str(e)) from None
    except BuildFailed as e:
        log.warning("deploy image for %s failed to build: %s", project.id, e)
        raise HTTPException(status_code=503, detail=IMAGE_FAILED_MESSAGE) from None
    except agents.AgentDidNotStart as e:
        log.warning("deploy of %s didn't start: %s", project.id, e)
        raise HTTPException(status_code=502, detail=DID_NOT_START_MESSAGE) from None
    return _view(app, runtime, key)


@router.get("/{project_id}/deployment")
async def get_deployment(request: Request, project: Owned) -> dict[str, Any]:
    async with request.app.state.sessionmaker() as s:
        runtime = await s.scalar(select(AgentRuntime).where(AgentRuntime.project_id == project.id))
        return _view(request.app, runtime)


@router.post("/{project_id}/undeploy")
async def undeploy_route(request: Request, _json: Json, project: Owned) -> dict[str, Any]:
    app = request.app
    try:
        runtime = await _exclusive(app, project.id, _undeploy(app, project.id))
    except RuntimeUnavailable as e:
        raise HTTPException(status_code=503, detail=str(e)) from None
    return _view(app, runtime)


def _shippable(path: str) -> bool:
    """Defence in depth: a package never holds secrets, but no `.env*` file (other than
    `.env.example`) and no path outside the package ever leaves anyway."""
    try:
        images._safe(path)
    except ValueError:
        return False
    return not any(p.startswith(".env") and p != ".env.example" for p in path.split("/"))


@router.get("/{project_id}/package.zip")
async def package_zip(request: Request, project: Owned) -> Response:
    async with request.app.state.sessionmaker() as s:
        build = await agents.latest_ready_build(s, project.id)
        if build is None:
            raise HTTPException(status_code=409, detail=NO_PACKAGE_MESSAGE)
        files = await images.package_files(s, build.id)
    folder = slugify(project.title, set())
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for path in sorted(files):
            if _shippable(path):
                z.writestr(f"{folder}/{path}", files[path])
    return Response(
        buf.getvalue(),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{folder}.zip"'},
    )
