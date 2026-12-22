"""Shared by preview and deploy: the build to run, its image, the container's env, waiting
for /health, and calling the agent with its key.

The agent's HTTP client is `app.state.agent_http` (tests give it FakeTarget's transport);
a native agent (a `native/…` name) is reached in-process through `app.state.native_http`.
"""

import asyncio
import logging
import time
from typing import Any

import httpx
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.agents.scope import is_native
from zerolag.builder.models import PrdVersion, Project
from zerolag.employees.plan import never_employee
from zerolag.generate.models import Build
from zerolag.runtime import images
from zerolag.runtime.models import AgentRuntime
from zerolag.runtime.target import ImageMissing, Volumes
from zerolag.versions import store as versions_store

log = logging.getLogger(__name__)

HEALTH_POLL_S = 0.5
HEALTH_REQUEST_TIMEOUT_S = 2.0
AGENT_TIMEOUT_S = 150.0
READ_TIMEOUT_S = 15.0  # reading the agent's run history: no model call, so it is quick
READ_MAX_BYTES = 32 * 1024 * 1024  # a reply larger than this is not read at all


class AgentDidNotStart(Exception):
    """The container ran but never answered /health in time, or exited."""


async def latest_ready_build(db: AsyncSession, project_id: str) -> Build | None:
    return await db.scalar(
        select(Build)
        .where(
            Build.project_id == project_id,
            Build.status == "ready",
            Build.candidate.is_(False),
        )
        .order_by(Build.created_at.desc(), Build.id.desc())
        .limit(1)
    )


async def current_build(db: AsyncSession, project_id: str) -> Build | None:
    """The build the agent runs: the pinned version's, else the latest version's. Falls back to
    the latest ready build for a project with no version rows."""
    return await versions_store.current_build(db, project_id) or await latest_ready_build(
        db, project_id
    )


async def _plan_of(db: AsyncSession, build: Build) -> dict[str, Any]:
    data = await db.scalar(
        select(PrdVersion.data).where(
            PrdVersion.project_id == build.project_id, PrdVersion.version == build.prd_version
        )
    )
    return data if isinstance(data, dict) else {}


async def plan_of(db: AsyncSession, build: Build) -> dict[str, Any]:
    """The plan (PRD data) of the version the build was made from; {} if it's gone."""
    return await _plan_of(db, build)


async def model_of(db: AsyncSession, build: Build) -> str:
    """The PRD's `modelTier.modelId` for the plan version the build was made from."""
    return str(((await _plan_of(db, build)).get("modelTier") or {}).get("modelId") or "")


async def tools_of(db: AsyncSession, build: Build) -> list[str]:
    """The tools of the plan version the build was made from (its token may call these)."""
    tools = (await _plan_of(db, build)).get("tools")
    return [t for t in tools if isinstance(t, str)] if isinstance(tools, list) else []


async def task_of(db: AsyncSession, build: Build) -> dict[str, Any] | None:
    """The plan's `task` settings when the build is a long-running agent, else None."""
    plan = await _plan_of(db, build)
    task = plan.get("task")
    if never_employee(str(plan.get("template", ""))) != "task" or not isinstance(task, dict):
        return None
    return task


def tool_call_limit(task: dict[str, Any]) -> int:
    """The plan's `limits.toolCalls` (150 when it names none): the cap on its tokens."""
    limits = task.get("limits")
    value = limits.get("toolCalls", limits.get("tool_calls")) if isinstance(limits, dict) else None
    return value if isinstance(value, int) and not isinstance(value, bool) else 150


async def runtime_for(db: AsyncSession, project: Project) -> AgentRuntime:
    """The project's runtime record, created (not committed) on first use."""
    row = await db.scalar(select(AgentRuntime).where(AgentRuntime.project_id == project.id))
    if row is None:
        row = AgentRuntime(project_id=project.id, owner_id=project.owner_id)
        db.add(row)
        await db.flush()
    return row


def labels(owner_id: str, project_id: str) -> dict[str, str]:
    return {"zerolag.owner": owner_id, "zerolag.project": project_id}


def agent_env(
    app: FastAPI,
    model: str,
    model_token: str,
    agent_key: str,
    public_url: str | None = None,
    webhook_secret: str | None = None,
) -> dict[str, str]:
    """DATABASE_URL stays unset: the agent keeps its run history in SQLite in the container."""
    env = {
        "MODEL": model,
        "MODEL_BASE_URL": app.state.settings.agent_gateway_url,
        "MODEL_API_KEY": model_token,
        "AGENT_API_KEY": agent_key,
        "ZEROLAG_TOOLS_URL": app.state.settings.agent_tools_url,
    }
    if public_url:
        env["PUBLIC_URL"] = public_url
    if webhook_secret:
        env["WEBHOOK_SECRET"] = webhook_secret
    return env


async def ensure_image(app: FastAPI, ref: str, build_id: str) -> str:
    """Build the image of a build once per process (Docker's layer cache covers restarts);
    returns its tag. No DB connection is held during the build."""
    tag = images.image_tag(ref, build_id)
    built: set[str] = app.state.agent_images
    if tag not in built:
        async with app.state.sessionmaker() as db:
            files = await images.package_files(db, build_id)
        await app.state.target.build(tag, files)
        built.add(tag)
    return tag


async def run_image(
    app: FastAPI, name: str, tag: str, env: dict[str, str], labels: dict[str, str], role: str,
    volumes: Volumes | None = None,
) -> str:  # fmt: skip
    """`target.run`, forgetting the image when it has gone (removed outside Zerolag), so the
    next `ensure_image` builds it again instead of trusting this process's cache."""
    try:
        return await app.state.target.run(name, tag, env, labels, role, volumes=volumes)
    except ImageMissing:
        app.state.agent_images.discard(tag)
        raise


def _http(app: FastAPI, name: str) -> httpx.AsyncClient:
    """The client that reaches `name`: the native router for a native agent, else the
    containers' client."""
    return app.state.native_http if is_native(name) else app.state.agent_http


async def wait_healthy(app: FastAPI, name: str, timeout: float) -> None:
    """Poll the container's /health until it answers 200; raise `AgentDidNotStart` when it
    exits or `timeout` seconds pass."""
    target = app.state.target
    url = f"{await target.url(name)}/health"
    deadline = time.monotonic() + timeout
    while True:
        try:
            r = await _http(app, name).get(url, timeout=HEALTH_REQUEST_TIMEOUT_S)
            if r.status_code == 200:
                return
        except httpx.HTTPError:
            pass
        if await target.status(name) != "running":
            raise AgentDidNotStart(f"{name} exited while starting")
        if time.monotonic() >= deadline:
            raise AgentDidNotStart(f"{name} didn't answer /health within {timeout:g}s")
        await asyncio.sleep(min(HEALTH_POLL_S, max(0.0, deadline - time.monotonic())))


async def call_agent(
    app: FastAPI,
    name: str,
    key: str,
    method: str,
    path: str,
    body: Any = None,
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    """One request to the agent with its key as the bearer. Raises httpx errors as is."""
    url = f"{await app.state.target.url(name)}{path}"
    return await _http(app, name).request(
        method,
        url,
        json=body,
        headers={"Authorization": f"Bearer {key}", "Accept": "application/json", **(headers or {})},
        timeout=AGENT_TIMEOUT_S,
    )


class ReplyTooLarge(Exception):
    """The agent's reply was over `READ_MAX_BYTES`; it was not read."""


async def get_agent(
    app: FastAPI,
    name: str,
    key: str,
    path: str,
    params: dict[str, str] | None = None,
    max_bytes: int = READ_MAX_BYTES,
) -> tuple[int, bytes]:
    """A GET to the agent with its key as the bearer: (status, body). The body is read up
    to `max_bytes` (else `ReplyTooLarge`). Raises httpx errors as is."""
    url = f"{await app.state.target.url(name)}{path}"
    headers = {"Authorization": f"Bearer {key}", "Accept": "application/json"}
    async with _http(app, name).stream(
        "GET", url, params=params, headers=headers, timeout=READ_TIMEOUT_S
    ) as r:
        body = bytearray()
        async for chunk in r.aiter_bytes():
            body += chunk
            if len(body) > max_bytes:
                raise ReplyTooLarge
        return r.status_code, bytes(body)
