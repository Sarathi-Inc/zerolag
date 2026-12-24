"""Deploying an agent, reached publicly through `/agents/<slug>/…` (see `proxy.py`), plus the
package as a zip.

Every agent (chat, io and, since plan 2, task) runs inside Zerolag (`zerolag.agents`): a deploy
builds no image and starts no container. The record points at the agent's deployed scope
(`AgentScope(project, "deployed").name()`), with its key and its `agent` model token sealed (so
Zerolag needs ZEROLAG_SECRET_KEY: without it the deploy is refused before anything changes),
and the router serves it at once. An agent deployed as a container before moves on its next
deploy: its history is copied from the container (`agents/legacy.py`), then the container goes
(its volume stays); a history that can't be read fails the deploy and the container keeps
serving.

A task container's move first drains it: the public proxy answers its new tasks (REST
`POST /v1/tasks`, MCP `start_task`, A2A messages) 503 with the template's draining sentence
(the container's own code can't be told to drain without stopping it), and its running and
queued tasks get up to `MOVE_WAIT_S` to end (its tasks.db read every `MOVE_POLL_S`). Then its
tasks.db is copied and the agent switches; once the container is stopped and copied once more,
the tasks it hadn't finished, copied as `interrupted`, get their ending and webhook from inside
Zerolag (`legacy.end_interrupted`). The container code path below (`_finish`, `_failed`) is
no longer reached by a deploy; plan 3 removes it with Docker.

Secrets: the agent's `AGENT_API_KEY` is shown to the person once, when it is made (first
deploy, or `rotateKey`), and only its hash is stored. Its `agent` model token is stored
hashed too. A redeploy keeps both by reading them back from the running container's
environment (checked against the stored hashes); when that container is gone, new ones are
made (and the new key is shown). Undeploy removes the container and revokes the token, so
the next deploy makes a new key.

A long-running (`task`) agent also gets a webhook secret (`whsec_` + base64 of 24 random
bytes): shown once as `webhookSecret` when it is made, kept sealed on its record
(`webhook_secret_sealed`) and across redeploys (read back like the key: from the record, or from
a container's `WEBHOOK_SECRET` when it moves, so receivers keep verifying with it; one that
isn't well formed or won't open is replaced), dropped by undeploy (kept sealed only while the
webhooks of the tasks undeploy ended may still be sent; the next deploy makes a new one), and
rotated by `POST /deployment/webhook-secret`, which seals a new one and restarts nothing (each delivery
reads the secret when it is sent). Its token carries the plan's tool-call limit and the
long-running flag.

A deploy answers at once (`deploying`, plus the key when one was made) and builds and
starts the agent in the background, so a slow first build never loses the key to a request
timeout; `GET /deployment` reports how it ends (`running`, or `failed` with the cause).

Assumes a single API process, like previews: the per-project lock lives in memory.
"""

import asyncio
import base64
import contextlib
import logging
import secrets
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Annotated, Any

import docker.errors
from fastapi import APIRouter, Body, Depends, FastAPI, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from zerolag.agents import config as agent_config
from zerolag.agents import legacy
from zerolag.agents.scope import AgentScope, is_native
from zerolag.assistant.runtime import seal
from zerolag.autonomy import history
from zerolag.builder.models import Project
from zerolag.builder.routes import Json
from zerolag.connections.crypto import ConnectionsError
from zerolag.generate.models import Build
from zerolag.proxy.tokens import ModelToken, hash_token, issue_token
from zerolag.runtime import agents, proxy
from zerolag.runtime.models import AgentRuntime, slugify
from zerolag.runtime.target import (
    AGENT_DATA,
    TEMPLATE,
    BuildFailed,
    RunFailed,
    RuntimeUnavailable,
    container_name,
    volume_name,
)
from zerolag.sharing.access import OwnerAgent
from zerolag.versions.models import AgentVersion

log = logging.getLogger(__name__)

HEALTH_TIMEOUT_S = 60.0
MOVE_WAIT_S = 300.0  # a task container's move: the longest wait for its tasks to end
MOVE_POLL_S = 2.0  # how often its tasks are read meanwhile
STOP_WAIT_S = 10.0  # on shutdown, how long a cancelled deploy may take to record itself
TOKEN_NAME = "Deployed agent"
AGENT_KEY_PREFIX = "zla_"  # recognisable (and secret-scannable) deployed agent keys
WEBHOOK_SECRET_PREFIX = "whsec_"  # Standard Webhooks
WEBHOOK_SECRET_BYTES = 24
SLUG_ATTEMPTS = 5

NOT_READY_MESSAGE = "Build and test the agent before deploying it."
BUSY_MESSAGE = "Zerolag is already deploying this agent."
DID_NOT_START_MESSAGE = "Your agent didn't start — deploy again."
IMAGE_FAILED_MESSAGE = "Zerolag couldn't build your agent's image — try again."
STOPPED_MESSAGE = "The agent stopped — deploy again."
STOP_FAILED_MESSAGE = "Zerolag couldn't stop your agent — try again."
NOT_DEPLOYED_MESSAGE = "Deploy the agent before rotating its webhook secret."
NOT_TASK_MESSAGE = "Only long-running agents have a webhook secret."
NO_SECRET_KEY_MESSAGE = "Agents need ZEROLAG_SECRET_KEY set."


class _NotReady(Exception):
    pass


class _Refused(Exception):
    """A webhook-secret rotation that can't happen; the message is the person's."""


class SecretKeyMissing(RuntimeUnavailable):
    """A chat or io agent keeps its key and token sealed: no key, no deploy (a 503)."""

    def __init__(self) -> None:
        super().__init__(NO_SECRET_KEY_MESSAGE)


def check_secret_key(settings: Any) -> None:
    try:
        seal("", settings)
    except ConnectionsError:
        raise SecretKeyMissing from None


def new_webhook_secret() -> str:
    return WEBHOOK_SECRET_PREFIX + base64.b64encode(
        secrets.token_bytes(WEBHOOK_SECRET_BYTES)
    ).decode("ascii")


def _webhook_secret_ok(value: str) -> bool:
    if not value.startswith(WEBHOOK_SECRET_PREFIX):
        return False
    try:
        raw = base64.b64decode(value[len(WEBHOOK_SECRET_PREFIX) :], validate=True)
    except ValueError:
        return False
    return len(raw) == WEBHOOK_SECRET_BYTES


def init_state(app: FastAPI) -> None:
    app.state.deploys = {}  # project id -> the deploy or undeploy in flight
    proxy.init_state(app)


async def shutdown(app: FastAPI) -> None:
    """Deployed containers keep running; a deploy still in flight is cancelled (its record
    says why, or the next startup settles it), and the public proxy's client is closed."""
    try:
        tasks = list(app.state.deploys.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.wait(tasks, timeout=STOP_WAIT_S)
    finally:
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


def _view(
    app: FastAPI,
    runtime: AgentRuntime | None,
    api_key: str | None = None,
    webhook_secret: str | None = None,
    version: int | None = None,
) -> dict:
    if runtime is None:
        return {
            "version": None,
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
        "version": version,
    }
    if api_key is not None:
        out["apiKey"] = api_key  # only when newly made: it is never shown again
    if webhook_secret is not None:
        out["webhookSecret"] = webhook_secret  # the same: shown once
    return out


async def deployed_version(app: FastAPI, runtime: AgentRuntime | None) -> int | None:
    """The number of the version the deployed build is, if it is one."""
    if runtime is None or not runtime.deployed_build_id:
        return None
    async with app.state.sessionmaker() as s:
        return await s.scalar(
            select(AgentVersion.number).where(AgentVersion.build_id == runtime.deployed_build_id)
        )


async def _view_of(
    app: FastAPI,
    runtime: AgentRuntime | None,
    api_key: str | None = None,
    webhook_secret: str | None = None,
) -> dict:
    return _view(app, runtime, api_key, webhook_secret, await deployed_version(app, runtime))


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


@dataclass
class _Plan:
    """What a deploy settled on before answering the request; the rest runs after."""

    project_id: str
    build_id: str
    owner_id: str
    model: str
    tools: list[str]
    slug: str
    name: str
    runtime_id: str
    token_id: str | None
    before: str  # the record's status before this deploy
    key_hash_before: str | None
    key_sealed_before: str | None = field(repr=False)
    old_env: dict[str, str] = field(repr=False)  # the old container's secrets
    key: str = field(repr=False)
    new_key: bool
    task: bool = False  # a long-running agent
    max_tool_calls: int | None = None
    webhook_secret: str | None = field(default=None, repr=False)
    new_secret: bool = False
    actor: str = "owner"  # who moved the agent to this build (its deploy history)
    rollback: bool = False  # the agent's own rollback (never watched)
    native: bool = False  # a chat or io agent: served inside Zerolag, no container
    # A native deploy replacing a container: its name (removed once the deploy is live) and,
    # when it was a chat or io agent, the build it served (its history is copied first).
    old_container: str | None = None
    legacy_build_id: str | None = None
    # Its history is fully inside Zerolag once this deploy is live (copied from the volume
    # already, or there was none to move): `legacy_copied_at` is set with the switch.
    # False while a container copy is still owed (`_retire` sets it).
    moved: bool = True
    # What the agent being replaced kept: `runs` (a chat or io agent's runs.db) or `tasks`.
    legacy_kind: str = "runs"


def _sealed(key: str, settings: Any) -> str | None:
    """The key sealed for the proxy; None when Zerolag has no ZEROLAG_SECRET_KEY (the agent
    deploys as before; use tokens are refused with the proxy's secret-key sentence)."""
    try:
        return seal(key, settings)
    except ConnectionsError:
        return None


async def _running_build(s: Any, project: Project | None) -> Build | None:
    """The build the running deployment serves, if it is running."""
    runtime = (
        await s.scalar(select(AgentRuntime).where(AgentRuntime.project_id == project.id))
        if project
        else None
    )
    if runtime is not None and runtime.deployed_status == "running" and runtime.deployed_build_id:
        return await s.get(Build, runtime.deployed_build_id)
    return None


async def _build_to_deploy(
    s: Any,
    project: Project | None,
    rotate_secret: bool,
    build_id: str | None = None,
    rotate_key: bool = False,
) -> Build:
    """The current build; for a secret rotation, the build that is deployed now; for a key
    rotation, the running build when there is one (a change waiting for deploy stays
    waiting); for a revert, the given ready build of this project."""
    if build_id is not None:
        build = await s.get(Build, build_id) if project else None
        if build is None or project is None or build.project_id != project.id:
            raise _NotReady
        if build.status != "ready":
            raise _NotReady
        return build
    if not rotate_secret:
        build = await _running_build(s, project) if rotate_key else None
        if build is None:
            build = await agents.current_build(s, project.id) if project else None
        if project is None or project.status != "ready" or build is None:
            raise _NotReady
        return build
    build = await _running_build(s, project)
    if build is None:
        raise _Refused(NOT_DEPLOYED_MESSAGE)
    if await agents.task_of(s, build) is None:
        raise _Refused(NOT_TASK_MESSAGE)
    return build


async def _prepare(
    app: FastAPI,
    project_id: str,
    rotate_key: bool,
    rotate_secret: bool = False,
    build_id: str | None = None,
    actor: str = "owner",
    rollback: bool = False,
) -> _Plan:
    """The quick part, answered to the request: check the build, fix the slug, choose the
    key (kept from the running agent unless it is new or rotated) and, for a `task`
    agent, the webhook secret (the same), and record `deploying` with that key's hash.
    Nothing slow (image build, start, history copy) happens here. A chat or io agent
    needs the secret key, and one replacing a container needs that container's keys:
    either missing is refused here, before anything changes."""
    target = app.state.target
    async with app.state.sessionmaker() as s:
        project = await s.get(Project, project_id)
        build = await _build_to_deploy(s, project, rotate_secret, build_id, rotate_key)
        assert project is not None
        build_id, owner_id = build.id, project.owner_id
        model = await agents.model_of(s, build)
        tools = await agents.tools_of(s, build)
        task = await agents.task_of(s, build)
        native = await _native(s, build)
        current = await s.scalar(select(AgentRuntime).where(AgentRuntime.project_id == project_id))
        previous = current.deployed_container if current else None
        previous_build = (
            await s.get(Build, current.deployed_build_id)
            if current and current.deployed_build_id
            else None
        )
        moves_history = previous_build is not None and await _native(s, previous_build)
        legacy_kind = await _kind(s, previous_build) if previous_build is not None else "runs"
        copied = current is not None and current.legacy_copied_at is not None
        known_slug = current.slug if current else None
        s.expunge(project)
    old_container = legacy_build_id = None
    if native:
        check_secret_key(app.state.settings)
        name = AgentScope(project_id, "deployed").name()
        if previous and not is_native(previous):
            old_container = previous
        # The keys are read back from the agent running now (sealed, or a container's env).
        found = await target.env(old_container or name)  # no Docker: refused here
        if moves_history and not copied and known_slug and previous_build is not None:
            if old_container and found is not None:
                legacy_build_id = previous_build.id  # copied from the container, live
            else:
                await _move_from_volume(
                    app, project_id, known_slug, previous_build.id, previous, legacy_kind
                )
        # The container is gone (lost, or removed by hand): what was sealed on the record
        # keeps the agent's key, token and webhook secret (each still checked below).
        old = found if found is not None else await sealed_env(app, project_id)
        slug = await _assign_slug(app, project)
    else:
        slug = await _assign_slug(app, project)
        name = container_name("deployed", slug)
        source = previous if previous and is_native(previous) else name
        old = await target.env(source) or {}  # no Docker: refused here, before anything changes

    async with app.state.sessionmaker() as s:
        runtime = await agents.runtime_for(s, project)
        key_hash = runtime.agent_key_hash
        key = old.get("AGENT_API_KEY", "")
        new_key = rotate_key or not key or key_hash is None or hash_token(key) != key_hash
        if new_key:
            key = AGENT_KEY_PREFIX + secrets.token_urlsafe(32)
        secret: str | None = None
        new_secret = False
        if task is not None:
            secret = old.get("WEBHOOK_SECRET", "")
            # undeployed since (no deployment recorded): a new one, as the old one went
            # with it (a kept one only signs the deliveries the undeploy owed)
            new_secret = rotate_secret or not _webhook_secret_ok(secret) or previous is None
            if new_secret:
                secret = new_webhook_secret()
        plan = _Plan(
            project_id=project_id,
            build_id=build_id,
            owner_id=owner_id,
            model=model,
            tools=tools,
            slug=slug,
            name=name,
            runtime_id=runtime.id,
            token_id=runtime.agent_token_id,
            before=runtime.deployed_status,
            key_hash_before=key_hash,
            key_sealed_before=runtime.agent_key_sealed,
            old_env=old,
            key=key,
            new_key=new_key,
            task=task is not None,
            max_tool_calls=agents.tool_call_limit(task) if task is not None else None,
            webhook_secret=secret,
            new_secret=new_secret,
            actor=actor,
            rollback=rollback,
            native=native,
            old_container=old_container,
            legacy_build_id=legacy_build_id,
            moved=legacy_build_id is None,
            legacy_kind=legacy_kind,
        )
        runtime.deployed_status = "deploying"
        # Stored now: the key is shown in this answer, before the agent has started. Sealed
        # too, whether new or kept: a use token is answered with it (the proxy).
        runtime.agent_key_hash = hash_token(key)
        runtime.agent_key_sealed = _sealed(key, app.state.settings)
        runtime.last_error = None
        await s.commit()
    return plan


async def sealed_env(app: FastAPI, project_id: str) -> dict[str, str]:
    """The agent's key, model token and webhook secret as sealed on its record, under the
    names a container's environment uses; a value that is missing or won't open is left
    out. The key is kept only when it matches the record's hash (`_prepare`), the token only
    while it still fits (`_agent_token`), the secret only when well-formed."""
    from zerolag.agents import router as native_router  # lazy: the native router imports much

    async with app.state.sessionmaker() as s:
        rt = await s.scalar(select(AgentRuntime).where(AgentRuntime.project_id == project_id))
    if rt is None:
        return {}
    out: dict[str, str] = {}
    for var, sealed in (
        ("AGENT_API_KEY", rt.agent_key_sealed),
        ("MODEL_API_KEY", rt.agent_token_sealed),
        ("WEBHOOK_SECRET", rt.webhook_secret_sealed),
    ):
        try:
            out[var] = native_router.open_sealed(app, sealed)
        except native_router.Unreadable:
            pass
    return out


async def _move_from_volume(
    app: FastAPI,
    project_id: str,
    slug: str,
    build_id: str,
    previous: str | None,
    kind: str = "runs",
) -> None:
    """The agent's container is gone (undeployed, or lost) but its history may still be on
    its volume: copy it now, before anything changes (a failure refuses the deploy). Before
    the agent was ever served inside Zerolag the volume is the source of truth; after (its
    native rows exist), only what is missing is added."""
    before_switch = not is_native(previous) and not await legacy.has_deployed_rows(app, project_id)
    await legacy.copy_from_volume(app, project_id, slug, build_id, update=before_switch, kind=kind)


async def _template(s: Any, build: Build) -> str:
    plan = await agents.plan_of(s, build)
    return str(plan.get("template") or "")


async def _native(s: Any, build: Build) -> bool:
    """Whether the build is deployed inside Zerolag (every kind of agent now)."""
    return agent_config.deploys_natively(await _template(s, build))


async def _kind(s: Any, build: Build) -> str:
    """What the build's container kept its history in: `tasks` (tasks.db) or `runs`."""
    return "tasks" if await _template(s, build) == "task" else "runs"


async def _agent_token(s: Any, plan: _Plan) -> tuple[str, ModelToken, bool]:
    """The agent's model token: the running agent's (read back from it) while it still fits
    the build, else a new one. (plaintext, row, whether it is new); not committed."""
    token = await s.get(ModelToken, plan.token_id) if plan.token_id else None
    plaintext = plan.old_env.get("MODEL_API_KEY", "")
    if (
        token is not None
        and token.revoked_at is None
        and plaintext
        and hash_token(plaintext) == token.token_hash
        and (token.tools or []) == plan.tools  # a token holds its own build's tools
        and token.long_running == plan.task  # and its own plan's limits
        and token.max_tool_calls == plan.max_tool_calls
    ):
        return plaintext, token, False
    plaintext, token = await issue_token(
        s,
        plan.owner_id,
        "agent",
        TOKEN_NAME,
        agent_id=plan.runtime_id,
        tools=plan.tools,
        max_tool_calls=plan.max_tool_calls,
        long_running=plan.task,
    )
    return plaintext, token, True


async def _finish(app: FastAPI, plan: _Plan) -> None:
    """The slow part, in the background: build the image, start the container with the
    plan's key, wait for /health, then record `running` (or `failed` with the cause). A chat
    or io agent has none of that: `_finish_native`."""
    if plan.native:
        await _finish_native(app, plan)
        return
    name = plan.name
    issued_token: str | None = None  # a token this deploy made, revoked if it fails
    try:
        tag = await agents.ensure_image(app, plan.slug, plan.build_id)
        async with app.state.sessionmaker() as s:
            plaintext, token, issued = await _agent_token(s, plan)
            if issued:
                issued_token = token.id
            await s.commit()
            new_token_id = token.id

        env = agents.agent_env(
            app,
            plan.model,
            plaintext,
            plan.key,
            public_url=app.state.settings.agent_public_url(plan.slug),
            webhook_secret=plan.webhook_secret,
        )
        # Same name: the target removes the previous container first (its image is kept).
        # The data volume is the same on every deploy, so run history survives redeploys.
        labels = agents.labels(plan.owner_id, plan.project_id)
        if plan.task:
            labels[TEMPLATE] = "task"  # stopped with 30 s to drain its tasks
        volumes = {volume_name(plan.slug): AGENT_DATA}
        await agents.run_image(app, name, tag, env, labels, "deployed", volumes)
        await agents.wait_healthy(app, name, HEALTH_TIMEOUT_S)
    except BaseException as e:
        log.warning("deploy of %s failed: %r", plan.project_id, e)
        await _shielded(_failed(app, plan, issued_token, e))
        raise

    async with app.state.sessionmaker() as s:
        runtime = await s.get(AgentRuntime, plan.runtime_id)
        assert runtime is not None
        if plan.token_id and plan.token_id != new_token_id:  # replaced: the old one is dead
            old_token = await s.get(ModelToken, plan.token_id)
            if old_token is not None and old_token.revoked_at is None:
                old_token.revoked_at = _now()
        runtime.deployed_build_id = plan.build_id
        runtime.deployed_container = name
        runtime.deployed_status = "running"
        runtime.agent_key_hash = hash_token(plan.key)
        runtime.agent_token_id = new_token_id
        runtime.deployed_at = _now()
        runtime.last_error = None
        await _record_live(s, plan)
        await s.commit()


async def _finish_native(app: FastAPI, plan: _Plan) -> None:
    """An agent goes live in one commit: a container's history copied first (when it
    replaces one; a task container drained first), the token kept or issued, key, token and
    a task agent's webhook secret sealed, the record pointed at the deployed scope. Then the
    container it replaced goes."""
    settings = app.state.settings
    draining = False
    try:
        if plan.old_container and plan.legacy_build_id:
            if plan.legacy_kind == "tasks":
                draining = True
                await _drain(app, plan.project_id, plan.old_container)
            await legacy.copy_from_container(
                app,
                plan.project_id,
                plan.old_container,
                plan.legacy_build_id,
                kind=plan.legacy_kind,
            )
        retired_token: str | None = None
        async with app.state.sessionmaker() as s:
            plaintext, token, _issued = await _agent_token(s, plan)
            runtime = await s.get(AgentRuntime, plan.runtime_id)
            assert runtime is not None
            if plan.token_id and plan.token_id != token.id:  # replaced: the old one is dead
                if plan.old_container:
                    retired_token = plan.token_id  # once its container has stopped
                else:
                    await _revoke(s, plan.token_id)
            if plan.moved and runtime.legacy_copied_at is None:
                runtime.legacy_copied_at = _now()
            runtime.deployed_build_id = plan.build_id
            runtime.deployed_container = plan.name
            runtime.deployed_status = "running"
            runtime.agent_key_hash = hash_token(plan.key)
            runtime.agent_key_sealed = seal(plan.key, settings)
            runtime.agent_token_sealed = seal(plaintext, settings)
            runtime.webhook_secret_sealed = (
                seal(plan.webhook_secret, settings) if plan.webhook_secret else None
            )
            runtime.agent_token_id = token.id
            runtime.deployed_at = _now()
            runtime.last_error = None
            await _record_live(s, plan)
            await s.commit()  # a token issued here exists only once this commits
    except BaseException as e:
        log.warning("deploy of %s failed: %r", plan.project_id, e)
        await _shielded(_failed(app, plan, None, e))
        raise
    finally:
        if draining:
            app.state.task_moves.discard(plan.project_id)
    if plan.moved and plan.legacy_kind == "tasks":
        await _end_moved(app, plan.project_id)  # copied from the volume already
    if plan.old_container:
        await _retire(app, plan, retired_token)


async def _drain(app: FastAPI, project_id: str, container: str) -> None:
    """Refuse the task container's new tasks (the public proxy answers them 503 while the
    project is in `task_moves`) and wait up to `MOVE_WAIT_S` for its queued and running
    tasks to end (a read that fails counts as tasks still running). A container that isn't
    running (exited, or failed) can't finish any: no wait, its unfinished tasks end
    interrupted. A status read that fails waits as before."""
    app.state.task_moves.add(project_id)
    try:
        status = await app.state.target.status(container)
    except Exception:  # noqa: BLE001 - unknown: wait as for a running one
        status = "running"
    if status != "running":
        log.info("%s isn't running: its unfinished tasks end interrupted", container)
        return
    loop = asyncio.get_running_loop()
    deadline = loop.time() + MOVE_WAIT_S
    while await _unfinished(app, container):
        left = deadline - loop.time()
        if left <= 0:
            log.info("%s still has tasks after %ss: they end interrupted", container, MOVE_WAIT_S)
            return
        await asyncio.sleep(min(MOVE_POLL_S, left))


async def _unfinished(app: FastAPI, container: str) -> bool:
    """Whether the container may still have tasks to finish. A read that fails (a file read
    mid-write, Docker busy) counts as yes: the wait goes on, and only the copy that follows
    it fails the move."""
    try:
        return await legacy.unfinished_tasks(app, container) > 0
    except legacy.LegacyUnreadable:
        return True


async def _end_moved(app: FastAPI, project_id: str) -> None:
    """The moved tasks that hadn't finished get their ending and webhook (once); the
    webhooks the container still owed for the tasks it finished start again here."""
    try:
        await legacy.end_interrupted(app, project_id)
        await legacy.resume_webhooks(app, project_id)
    except Exception:  # the startup sweep writes what is missing
        log.exception("could not end the tasks a move interrupted")


async def _revoke(s: Any, token_id: str) -> None:
    token = await s.get(ModelToken, token_id)
    if token is not None and token.revoked_at is None:
        token.revoked_at = _now()


async def _retire(app: FastAPI, plan: _Plan, retired_token: str | None) -> None:
    """Stop the container a native deploy replaced, then revoke the token it alone used (its
    requests in flight keep their model access until it stops), copy once more (the runs it
    served between the first copy and the switch; only what is missing), mark the history
    moved and remove the container; its volume stays. If the stop or the copy fails, the
    container is left and `legacy_copied_at` stays empty: the next startup copies again
    before any orphan sweep."""
    old = plan.old_container
    assert old is not None
    stopped = True
    try:
        await app.state.target.stop(old)
    except Exception as e:  # noqa: BLE001 - the deploy is live; only the clean-up waits
        stopped = False
        log.warning("could not stop %s after moving it inside Zerolag: %r", old, e)
    if retired_token is not None:
        with contextlib.suppress(Exception):
            async with app.state.sessionmaker() as s:
                await _revoke(s, retired_token)
                await s.commit()
    if not stopped:
        return
    if plan.legacy_build_id:
        tasks = plan.legacy_kind == "tasks"
        try:
            # A task copied as interrupted is copied again whole (the container may have
            # finished it since); every other row only adds what is missing.
            await legacy.copy_from_container(
                app,
                plan.project_id,
                old,
                plan.legacy_build_id,
                update=tasks,
                kind=plan.legacy_kind,
            )
            await _mark_moved(app, plan.project_id)
        except Exception as e:  # noqa: BLE001
            log.warning("could not copy %s's last runs; startup tries again: %r", old, e)
            return
        if tasks:
            await _end_moved(app, plan.project_id)
    try:
        await app.state.target.remove(old)
    except Exception as e:  # noqa: BLE001
        log.warning("could not remove %s after moving it inside Zerolag: %r", old, e)


async def _mark_moved(app: FastAPI, project_id: str) -> None:
    async with app.state.sessionmaker() as s:
        runtime = await s.scalar(select(AgentRuntime).where(AgentRuntime.project_id == project_id))
        if runtime is not None and runtime.legacy_copied_at is None:
            runtime.legacy_copied_at = _now()
        await s.commit()


async def _record_live(s: Any, plan: _Plan) -> None:
    """A deploy that moved the agent to another version notes it in the deploy history (a
    key or secret rotation redeploys the same version and writes nothing)."""
    number = await s.scalar(
        select(AgentVersion.number).where(
            AgentVersion.build_id == plan.build_id, AgentVersion.project_id == plan.project_id
        )
    )
    if number is None:  # not a version (a build made before versions existed)
        return
    last = await history.last_event(s, plan.project_id)
    if last is not None and last.version_number == number:
        return
    await history.record_live(
        s, plan.project_id, plan.owner_id, number, plan.build_id, plan.actor, rollback=plan.rollback
    )


async def _deploy(
    app: FastAPI,
    project_id: str,
    rotate_key: bool,
    ready: "asyncio.Future[Any]",
    rotate_secret: bool = False,
    build_id: str | None = None,
    actor: str = "owner",
    rollback: bool = False,
) -> None:
    """`_prepare`, whose outcome answers the request through `ready`, then `_finish`."""
    try:
        plan = await _prepare(app, project_id, rotate_key, rotate_secret, build_id, actor, rollback)
        async with app.state.sessionmaker() as s:
            runtime = await s.get(AgentRuntime, plan.runtime_id)
            assert runtime is not None
            s.expunge(runtime)
    except BaseException as e:
        if not ready.done():
            ready.set_exception(e)
        raise
    if not ready.done():
        ready.set_result(
            (
                runtime,
                plan.key if plan.new_key else None,
                plan.webhook_secret if plan.new_secret else None,
            )
        )
    await _finish(app, plan)


async def _failed(
    app: FastAPI, plan: _Plan, issued_token: str | None, error: BaseException
) -> None:
    """Record why the deploy failed. When the previous container still serves (the deploy
    failed before replacing it) the record stays `running`, with the old key's hash back
    and the cause in `error`; otherwise it is `failed` with the cause."""
    if plan.native:
        await _failed_native(app, plan, error)
        return
    name = plan.name
    started = await _status(app, name)
    message = _failure_message(error)
    async with app.state.sessionmaker() as s:
        runtime = await s.get(AgentRuntime, plan.runtime_id)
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
            elif started == "running" and plan.before == "running":
                runtime.deployed_status = "running"  # the previous container still serves
                runtime.agent_key_hash = plan.key_hash_before  # with its own key
                runtime.agent_key_sealed = plan.key_sealed_before
            else:
                runtime.deployed_status = "failed"
                if plan.before not in ("none", "stopped"):
                    runtime.deployed_container = name
            runtime.last_error = message
        await s.commit()


async def _failed_native(app: FastAPI, plan: _Plan, error: BaseException) -> None:
    """A native deploy changes the record only in its last commit, so the agent that served
    before still does: it stays `running` (with its own key) when it was, and a container it
    would have replaced still runs. Otherwise the record is `failed`. The cause is kept."""
    serving = plan.before == "running" and (
        plan.old_container is None or await _status(app, plan.old_container) == "running"
    )
    async with app.state.sessionmaker() as s:
        runtime = await s.get(AgentRuntime, plan.runtime_id)
        if runtime is not None:
            runtime.deployed_status = "running" if serving else "failed"
            if serving:
                runtime.agent_key_hash = plan.key_hash_before
                runtime.agent_key_sealed = plan.key_sealed_before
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
    """Take the agent offline. A task agent's unfinished tasks end first, `cancelled` with a
    plain sentence, and their webhooks start (`durable.end_offline`), while its model token
    and webhook secret still exist. Then the container (if any) goes, the token is revoked
    and the keys are dropped. The sealed webhook secret is kept only while a delivery may
    still be owed (a task that ended inside the retry window has a webhook): each attempt
    reads it when it is sent. The next deploy makes a new secret either way (`_prepare`)."""
    from zerolag.agents.task import durable as task_durable  # lazy: the runtime imports much

    async with app.state.sessionmaker() as s:
        exists = await s.scalar(
            select(AgentRuntime.id).where(AgentRuntime.project_id == project_id)
        )
    if exists is None:
        return None
    _ended, webhooks_owed = await task_durable.end_offline(app, project_id)
    async with app.state.sessionmaker() as s:
        runtime = await s.scalar(select(AgentRuntime).where(AgentRuntime.project_id == project_id))
        if runtime is None:
            return None
        if runtime.slug and not is_native(runtime.deployed_container):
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
        runtime.agent_key_sealed = None
        runtime.agent_token_sealed = None
        if not webhooks_owed:  # else kept for the deliveries owed; a deploy makes a new one
            runtime.webhook_secret_sealed = None  # as a container's went with it
        runtime.last_error = None
        await s.commit()
        await s.refresh(runtime)
        s.expunge(runtime)
        return runtime


def _retrieve(task: "asyncio.Task[Any]") -> None:
    if not task.cancelled():
        task.exception()


def _track(app: FastAPI, project_id: str, coro: Any) -> "asyncio.Task[Any]":
    """One deploy or undeploy per project at a time (a second one is refused, not queued),
    in its own task so a dropped request doesn't abandon it half-way."""
    running: dict[str, asyncio.Task[Any]] = app.state.deploys
    if project_id in running:
        coro.close()
        raise HTTPException(status_code=409, detail=BUSY_MESSAGE)
    task = asyncio.create_task(coro)
    running[project_id] = task
    task.add_done_callback(lambda _t: running.pop(project_id, None))
    task.add_done_callback(_retrieve)
    return task


async def _exclusive(app: FastAPI, project_id: str, coro: Any) -> Any:
    return await asyncio.shield(_track(app, project_id, coro))


async def _start_deploy(
    app: FastAPI,
    project_id: str,
    rotate_key: bool,
    rotate_secret: bool = False,
    build_id: str | None = None,
    actor: str = "owner",
    rollback: bool = False,
    task_out: "list[asyncio.Task[Any]] | None" = None,
) -> tuple[AgentRuntime, str | None, str | None]:
    """Start a deploy; answer as soon as its quick part is done (the rest carries on):
    the runtime, and the key and webhook secret when they were made. `actor` is who moved the
    agent ("agent" for a rollback or an automatic release, `rollback` telling them apart),
    kept in the deploy history. A caller that must see how the rest ended (even when it ends
    before this returns) passes a list: the deploy's task is appended to it at once."""
    ready: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
    ready.add_done_callback(_retrieve_future)
    task = _track(
        app,
        project_id,
        _deploy(app, project_id, rotate_key, ready, rotate_secret, build_id, actor, rollback),
    )
    if task_out is not None:
        task_out.append(task)
    return await asyncio.shield(ready)


def _retrieve_future(f: "asyncio.Future[Any]") -> None:
    if not f.cancelled():
        f.exception()  # the request may be gone; never "exception was never retrieved"


async def settle(app: FastAPI, project_id: str) -> None:
    """Wait for this project's deploy or undeploy in flight, if any (tests, shutdown)."""
    task = app.state.deploys.get(project_id)
    if task is not None:
        with contextlib.suppress(BaseException):
            await asyncio.shield(task)


async def _resume_move(app: FastAPI, project_id: str, slug: str, kind: str = "runs") -> bool:
    """Copy what a native agent's old container (or, once it is gone, its volume) still holds
    that isn't inside Zerolag yet; only missing rows are added (the switch is behind us),
    except a task's, copied again whole until its ending is written (then written here).
    Whether the history is now fully moved."""
    old = container_name("deployed", slug)
    tasks = kind == "tasks"
    try:
        if await app.state.target.status(old) != "missing":
            await app.state.target.stop(old)
            await legacy.copy_from_container(
                app, project_id, old, legacy.UNKNOWN_BUILD, update=tasks, kind=kind
            )
        else:
            await legacy.copy_from_volume(
                app, project_id, slug, legacy.UNKNOWN_BUILD, update=tasks, kind=kind
            )
    except Exception as e:  # noqa: BLE001 - retried at the next startup
        log.warning("could not finish moving %s inside Zerolag: %r", project_id, e)
        return False
    if tasks:
        await _end_moved(app, project_id)
    return True


async def startup(app: FastAPI) -> None:
    """Deployed containers keep running across restarts (`unless-stopped`). A record that
    says running whose container is gone or exited becomes failed; a deploy cut short by the
    restart is settled by what its container is doing now. A native agent has no container:
    its record is never failed for that, and a redeploy cut short leaves it running as it
    was. A native agent whose container days' history isn't fully copied yet (the deploy's
    last copy failed) is copied again, and its old container is kept until that works. Then,
    and only once the records were read, deployed containers no record knows of (left by a
    wiped database, or replaced by a native deploy) go."""
    try:
        keep: set[str] = set()
        async with app.state.sessionmaker() as s:
            rows = list(await s.scalars(select(AgentRuntime)))
            for runtime in rows:
                if (
                    is_native(runtime.deployed_container)
                    and runtime.slug
                    and runtime.legacy_copied_at is None
                ):
                    build = (
                        await s.get(Build, runtime.deployed_build_id)
                        if runtime.deployed_build_id
                        else None
                    )
                    kind = await _kind(s, build) if build is not None else "runs"
                    if await _resume_move(app, runtime.project_id, runtime.slug, kind):
                        runtime.legacy_copied_at = _now()
                    else:
                        keep.add(container_name("deployed", runtime.slug))
                name = runtime.deployed_container or (
                    container_name("deployed", runtime.slug) if runtime.slug else None
                )
                if name is None or runtime.deployed_status in ("none", "stopped"):
                    continue
                keep.add(name)
                if runtime.deployed_status not in ("running", "deploying"):
                    continue
                if is_native(name):
                    runtime.deployed_status = "running"  # it changes only when a deploy ends
                    continue
                status = await app.state.target.status(name)
                if status != "running":
                    runtime.deployed_status = "failed"
                    runtime.last_error = STOPPED_MESSAGE
                elif runtime.deployed_status == "deploying":
                    runtime.deployed_status = "running"
            await s.commit()
        await app.state.target.remove_orphans("deployed", keep=keep)
    except RuntimeUnavailable:
        log.info("no Docker daemon: deployed agents aren't checked")
    except Exception:
        log.exception("could not check deployed agents")


# --- routes ---------------------------------------------------------------------------------

router = APIRouter(prefix="/api/projects", tags=["deploy"])


async def _owned(access: OwnerAgent) -> Project:
    """Resolved before the body is validated, so another person's project is a 404 first.
    Deploying is the owner's alone: a collaborator gets 403."""
    project = access.project
    await access.scope.db.commit()  # hold no connection while the agent builds and starts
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
    """Answers at once with `deploying` (and the new key, when one was made); the image
    build and start carry on in the background: GET /deployment reports how it ends."""
    app = request.app
    if project.status != "ready":
        raise HTTPException(status_code=409, detail=NOT_READY_MESSAGE)
    rotate = bool(body and body.rotate_key)
    try:
        runtime, key, secret = await _start_deploy(app, project.id, rotate)
    except _NotReady:
        raise HTTPException(status_code=409, detail=NOT_READY_MESSAGE) from None
    except RuntimeUnavailable as e:
        raise HTTPException(status_code=503, detail=str(e)) from None
    return await _view_of(app, runtime, key, secret)


class _Contained(Exception):
    """The agent still runs as a container: a rotation moves it (a deploy)."""


async def _rotate_secret(app: FastAPI, project_id: str) -> tuple[AgentRuntime, str]:
    """Seal a new webhook secret on a running task agent's record. Nothing restarts: each
    delivery reads the secret when it is sent, so the next one signs with this."""
    settings = app.state.settings
    async with app.state.sessionmaker() as s:
        project = await s.get(Project, project_id)
        await _build_to_deploy(s, project, True)  # _Refused unless a running task agent
        runtime = await s.scalar(select(AgentRuntime).where(AgentRuntime.project_id == project_id))
        assert runtime is not None
        if not is_native(runtime.deployed_container):
            raise _Contained
        check_secret_key(settings)
        secret = new_webhook_secret()
        runtime.webhook_secret_sealed = seal(secret, settings)
        await s.commit()
        await s.refresh(runtime)
        s.expunge(runtime)
        return runtime, secret


@router.post("/{project_id}/deployment/webhook-secret")
async def rotate_webhook_secret(request: Request, _json: Json, project: Owned) -> dict[str, Any]:
    """A new webhook secret for a running long-running agent, in effect at once (nothing
    restarts; the key stays). One still running as a container is moved inside Zerolag with
    it (a deploy of its deployed build). The secret is in this answer only."""
    app = request.app
    try:
        try:
            runtime, secret = await _exclusive(app, project.id, _rotate_secret(app, project.id))
            key = None
        except _Contained:
            runtime, key, secret = await _start_deploy(app, project.id, False, rotate_secret=True)
    except _Refused as e:
        raise HTTPException(status_code=409, detail=str(e)) from None
    except RuntimeUnavailable as e:
        raise HTTPException(status_code=503, detail=str(e)) from None
    return await _view_of(app, runtime, key, secret)


@router.get("/{project_id}/deployment")
async def get_deployment(request: Request, project: Owned) -> dict[str, Any]:
    async with request.app.state.sessionmaker() as s:
        runtime = await s.scalar(select(AgentRuntime).where(AgentRuntime.project_id == project.id))
        return await _view_of(request.app, runtime)


@router.post("/{project_id}/undeploy")
async def undeploy_route(request: Request, _json: Json, project: Owned) -> dict[str, Any]:
    app = request.app
    try:
        runtime = await _exclusive(app, project.id, _undeploy(app, project.id))
    except RuntimeUnavailable as e:
        raise HTTPException(status_code=503, detail=str(e)) from None
    except docker.errors.APIError as e:
        log.warning("undeploy of %s failed: %s", project.id, e)
        raise HTTPException(status_code=503, detail=STOP_FAILED_MESSAGE) from None
    return await _view_of(app, runtime)
