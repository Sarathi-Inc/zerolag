"""`/v1` calls that put an agent online or take it off, and pause or resume an AI employee.
Reading the deployment needs `read` (it names no secret); the rest need `deploy`. Each runs the
Studio's own logic.

With the token's `confirm_risky` on, deploying and taking offline become confirmation requests
the owner answers in Zerolag; approving runs the same logic as the owner ("owner" is the actor in
the deploy history, as the Studio's own button). With it off they run at once and the deploy is
the token's ("token" in the deploy history). Pausing and resuming are always direct.

A deploy never rotates the agent's key and no answer, request or result ever holds one (nor a
long-running agent's webhook secret): both stay with the owner in the Studio.

A token with `deploy` may also ask for a use token for one agent, for a backend: always a
request. Once the owner approves, the new token's plaintext is kept sealed in the request's
result and shown once, to the asking token only
(`GET /v1/requests/{id}?reveal=token`)."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

import docker.errors
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.accounts.models import User
from zerolag.assistant.runtime import seal
from zerolag.builder.models import Project
from zerolag.employees import routes as employee_routes
from zerolag.employees.models import Employee
from zerolag.handoffs import members
from zerolag.outside import tokens
from zerolag.outside.keys import OutsideRefused
from zerolag.public_api import requests
from zerolag.public_api.body import created, json_body
from zerolag.public_api.core import Ctx, Requested, agent, call
from zerolag.runtime import deploy
from zerolag.runtime.models import AgentRuntime
from zerolag.runtime.target import RuntimeUnavailable
from zerolag.sharing.access import TOKEN
from zerolag.versions import store as versions_store
from zerolag.versions.models import AgentVersion

DEPLOY = "deploy_agent"
UNDEPLOY = "undeploy_agent"
NOT_AN_EMPLOYEE = "Only an AI employee can be paused or resumed."
ALWAYS_ON = "An AI employee is always on: pause or resume it instead."
NOT_DEPLOYED = "This agent isn't deployed."
OFFLINE = ("none", "stopped")  # deployed statuses with nothing to take offline
USE_TOKEN = requests.USE_TOKEN_CALL
USE_TOKEN_DAYS = (30, 90, 365)
USE_TOKEN_DEFAULT_DAYS = 90
BAD_USE_TOKEN = (
    'Send {"name": …} and optionally "expires_in_days", "daily_cap_usd" and "approve" '
    "(true or false)."
)
BAD_USE_EXPIRY = "Choose 30, 90 or 365 days for the token to expire."
BAD_USE_CAP = "Choose a daily spending cap from $0.50 up to this token's own cap."
NO_SECRET_KEY = "Use tokens need Zerolag's secret key to be set."


async def _employee(db: AsyncSession, project_id: str) -> Employee | None:
    return await db.scalar(select(Employee).where(Employee.project_id == project_id))


async def _runtime(db: AsyncSession, project_id: str) -> AgentRuntime | None:
    return await db.scalar(select(AgentRuntime).where(AgentRuntime.project_id == project_id))


async def _current_number(db: AsyncSession, project_id: str) -> int | None:
    current = await versions_store.current_version(db, project_id)
    return current.number if current is not None else None


# --- reading -----------------------------------------------------------------------------


@call("GET", "/v1/agents/{project_id}/deployment", "get_deployment", "read")
async def get_deployment(ctx: Ctx, project_id: str) -> dict[str, Any]:
    """Where the agent is deployed and how it is doing."""
    return await get_deployment_view(ctx, project_id)


async def get_deployment_view(ctx: Ctx, project_id: str) -> dict[str, Any]:
    """The Studio's deployment view without its slug or any key, in `/v1`'s names."""
    access = await agent(ctx, project_id, "owner")
    app = ctx.request.app
    shown = await deploy._view_of(app, await _runtime(ctx.db, access.project.id))
    endpoints = shown["endpoints"]
    return {
        "status": shown["status"],
        "endpoints": None
        if endpoints is None
        else {
            "rest": endpoints["rest"],
            "mcp": endpoints["mcp"],
            "a2a_card": endpoints["a2aCard"],
            "a2a": endpoints["a2a"],
        },
        "deployed_at": shown["deployedAt"],
        "version": shown["version"],
        "error": shown["error"],
    }


# --- deploy ------------------------------------------------------------------------------


async def _start(app: FastAPI, project_id: str, build_id: str | None, actor: str) -> dict:
    """The Studio's deploy, keeping the agent's key; the key and secret it may make are never
    answered."""
    try:
        runtime, _key, _secret = await deploy._start_deploy(
            app, project_id, False, build_id=build_id, actor=actor
        )
    except deploy._NotReady:
        raise OutsideRefused(409, deploy.NOT_READY_MESSAGE) from None
    except RuntimeUnavailable as e:
        raise OutsideRefused(503, str(e)) from None
    return {"status": runtime.deployed_status}


async def _refuse_deploy_early(db: AsyncSession, project: Project) -> None:
    if await _employee(db, project.id) is not None:
        raise OutsideRefused(409, ALWAYS_ON)
    if project.status != "ready":
        raise OutsideRefused(409, deploy.NOT_READY_MESSAGE)


@call("POST", "/v1/agents/{project_id}/deploy", DEPLOY, "deploy")
async def deploy_agent(ctx: Ctx, project_id: str) -> Any:
    """Deploy the agent's current version."""
    return created(await deploy_agent_view(ctx, project_id), 202)


async def deploy_agent_view(ctx: Ctx, project_id: str) -> dict[str, Any]:
    access = await agent(ctx, project_id, "owner")
    project, db = access.project, ctx.db
    await _refuse_deploy_early(db, project)
    number = await _current_number(db, project.id)
    if ctx.token.confirm_risky:
        name = await members.name_of(db, ctx.owner.id, project.id)
        summary = f"Deploy {name}" + (f" version {number}" if number is not None else "")
        pin = {"version": number}
        raise Requested(await requests.create(db, ctx.token, DEPLOY, project, summary, pin, {}))
    await db.commit()  # hold no connection while the deploy starts
    return await _start(ctx.request.app, project.id, None, TOKEN)


async def _deploy_stale(db: AsyncSession, project: Project, pin: dict, payload: dict) -> bool:
    return await _current_number(db, project.id) != pin.get("version")


async def _deploy_as_owner(
    app: FastAPI, owner: User, project: Project, pin: dict, payload: dict
) -> dict[str, Any]:
    """Deploys the pinned version (its own build), as the Studio's button."""
    async with app.state.sessionmaker() as db:
        project = await db.get(Project, project.id)
        if project is None or await _deploy_stale(db, project, pin, payload):
            raise OutsideRefused(409, requests.OUT_OF_DATE)
        await _refuse_deploy_early(db, project)
        build_id = await db.scalar(
            select(AgentVersion.build_id).where(
                AgentVersion.project_id == project.id, AgentVersion.number == pin.get("version")
            )
        )
    return await _start(app, project.id, build_id, "owner")


# --- undeploy ----------------------------------------------------------------------------


async def _deployed_number(db: AsyncSession, project_id: str) -> int | None:
    """The version the deployment serves (as `deploy.deployed_version`), on this session."""
    runtime = await _runtime(db, project_id)
    if runtime is None or not runtime.deployed_build_id:
        return None
    return await db.scalar(
        select(AgentVersion.number).where(AgentVersion.build_id == runtime.deployed_build_id)
    )


async def _undeploy(app: FastAPI, project_id: str) -> dict[str, Any]:
    """The Studio's undeploy."""
    try:
        runtime = await deploy._exclusive(app, project_id, deploy._undeploy(app, project_id))
    except RuntimeUnavailable as e:
        raise OutsideRefused(503, str(e)) from None
    except docker.errors.APIError:
        raise OutsideRefused(503, deploy.STOP_FAILED_MESSAGE) from None
    return {"status": runtime.deployed_status if runtime is not None else "none"}


@call("POST", "/v1/agents/{project_id}/undeploy", UNDEPLOY, "deploy")
async def undeploy_agent(ctx: Ctx, project_id: str) -> dict[str, Any]:
    """Take the agent offline."""
    return await undeploy_agent_view(ctx, project_id)


async def undeploy_agent_view(ctx: Ctx, project_id: str) -> dict[str, Any]:
    access = await agent(ctx, project_id, "owner")
    project, db = access.project, ctx.db
    runtime = await _runtime(db, project.id)
    if runtime is None or runtime.deployed_status in OFFLINE:
        raise OutsideRefused(409, NOT_DEPLOYED)
    if ctx.token.confirm_risky:
        name = await members.name_of(db, ctx.owner.id, project.id)
        pin = {"version": await _deployed_number(db, project.id)}
        summary = f"Take {name} offline"
        raise Requested(await requests.create(db, ctx.token, UNDEPLOY, project, summary, pin, {}))
    await db.commit()  # hold no connection while the container stops
    return await _undeploy(ctx.request.app, project.id)


async def _undeploy_stale(db: AsyncSession, project: Project, pin: dict, payload: dict) -> bool:
    """Another version went live since the request was made."""
    return await _deployed_number(db, project.id) != pin.get("version")


async def _undeploy_as_owner(
    app: FastAPI, owner: User, project: Project, pin: dict, payload: dict
) -> dict[str, Any]:
    async with app.state.sessionmaker() as db:
        if await _undeploy_stale(db, project, pin, payload):
            raise OutsideRefused(409, requests.OUT_OF_DATE)
    return await _undeploy(app, project.id)


# --- pause and resume --------------------------------------------------------------------


async def _set_status(ctx: Ctx, project_id: str, status: str) -> dict[str, Any]:
    """The Studio's pause or resume (it commits): always direct."""
    access = await agent(ctx, project_id, "owner")
    employee = await _employee(ctx.db, access.project.id)
    if employee is None:
        raise OutsideRefused(409, NOT_AN_EMPLOYEE)
    settings = ctx.request.app.state.settings
    out = await employee_routes._set_status(ctx.db, ctx.owner, employee.id, status, settings)
    return {"status": out["status"]}


@call("POST", "/v1/agents/{project_id}/pause", "pause_employee", "deploy")
async def pause_employee(ctx: Ctx, project_id: str) -> dict[str, Any]:
    """Pause an AI employee: it takes no new tasks until resumed."""
    return await pause_employee_view(ctx, project_id)


async def pause_employee_view(ctx: Ctx, project_id: str) -> dict[str, Any]:
    return await _set_status(ctx, project_id, "paused")


@call("POST", "/v1/agents/{project_id}/resume", "resume_employee", "deploy")
async def resume_employee(ctx: Ctx, project_id: str) -> dict[str, Any]:
    """Resume a paused AI employee."""
    return await resume_employee_view(ctx, project_id)


async def resume_employee_view(ctx: Ctx, project_id: str) -> dict[str, Any]:
    return await _set_status(ctx, project_id, "active")


# --- use tokens for backends -------------------------------------------------------------


def _expires_in(days: Any) -> int:
    if days is None:
        return USE_TOKEN_DEFAULT_DAYS
    if isinstance(days, bool) or days not in USE_TOKEN_DAYS:
        raise OutsideRefused(422, BAD_USE_EXPIRY)
    return int(days)


def _use_cap(cap: Any, most: Decimal) -> Decimal:
    """The asked cap (the asking token's own when none), from $0.50 up to `most`."""
    if cap is None:
        return most
    if isinstance(cap, bool) or not isinstance(cap, int | float | str):
        raise OutsideRefused(422, BAD_USE_CAP)
    try:
        amount = Decimal(str(cap))
    except InvalidOperation:
        raise OutsideRefused(422, BAD_USE_CAP) from None
    if not amount.is_finite() or amount < tokens.MIN_CAP or amount > most:
        raise OutsideRefused(422, BAD_USE_CAP)
    return amount.quantize(Decimal("0.01"))


REQUEST_USE_TOKEN_BODY = {
    "name": "text, 1 to 60 characters on one line: the new token's name",
    "expires_in_days": "optional: 30, 90 or 365 (default 90)",
    "daily_cap_usd": "optional number or text: from 0.50 up to this token's own cap (default it)",
    "approve": "optional true or false (default false): it may also answer its tasks' approvals",
}


@call(
    "POST",
    "/v1/agents/{project_id}/tokens/requests",
    USE_TOKEN,
    "deploy",
    body=REQUEST_USE_TOKEN_BODY,
)
async def request_use_token(ctx: Ctx, project_id: str) -> Any:
    """Ask the owner for a use token for one deployed agent; it always waits for them."""
    body = await json_body(ctx.request, BAD_USE_TOKEN)
    return await request_use_token_view(
        ctx,
        project_id,
        body.get("name"),
        body.get("expires_in_days"),
        body.get("daily_cap_usd"),
        body.get("approve", False),
    )


async def request_use_token_view(
    ctx: Ctx,
    project_id: str,
    name: Any,
    expires_in_days: Any = None,
    daily_cap_usd: Any = None,
    approve: Any = False,
) -> dict[str, Any]:
    """Always a request (even with the token's confirmations off): the owner approves a new
    token. Its plaintext is never in this answer."""
    if not isinstance(name, str):
        raise OutsideRefused(422, tokens.BAD_NAME)
    if not isinstance(approve, bool):
        raise OutsideRefused(422, BAD_USE_TOKEN)
    cleaned = tokens.clean_name(name)
    if not ctx.request.app.state.settings.zerolag_secret_key.get_secret_value():
        raise OutsideRefused(503, NO_SECRET_KEY)  # its plaintext could never be kept sealed
    days = _expires_in(expires_in_days)
    cap = _use_cap(daily_cap_usd, ctx.token.daily_cap_usd)
    access = await agent(ctx, project_id, "owner")
    project, db = access.project, ctx.db
    agent_name = await members.name_of(db, ctx.owner.id, project.id)
    what = "use and approve for" if approve else "use"
    summary = f"A token for {cleaned} to {what} {agent_name}"
    pin = {"requested_by": ctx.token.id}  # the asking token, never from the body
    payload = {
        "name": cleaned,
        "expires_in_days": days,
        "daily_cap_usd": str(cap),
        "approve": approve,
    }
    raise Requested(await requests.create(db, ctx.token, USE_TOKEN, project, summary, pin, payload))


async def _use_token_stale(db: AsyncSession, project: Project, pin: dict, payload: dict) -> bool:
    return False  # it makes a new token: nothing about the agent can move on


async def _make_use_token(
    app: FastAPI, owner: User, project: Project, pin: dict, payload: dict
) -> dict[str, Any]:
    """The new token, committed; its plaintext only sealed in the request's result."""
    settings = app.state.settings
    if not settings.zerolag_secret_key.get_secret_value():
        raise OutsideRefused(503, NO_SECRET_KEY)
    async with app.state.sessionmaker() as db:
        _token, plaintext = await tokens.create_use_token(
            db,
            owner.id,
            project_id=project.id,
            name=payload["name"],
            daily_cap_usd=Decimal(payload["daily_cap_usd"]),
            expires_at=datetime.now(UTC) + timedelta(days=int(payload["expires_in_days"])),
            requested_by_id=pin["requested_by"],
            approve=payload.get("approve") is True,
            settings=settings,
        )
        sealed = seal(plaintext, settings)  # before the commit: a failure leaves no token
        await db.commit()
    return {requests.SECRET: sealed}


requests.register(DEPLOY, _deploy_as_owner, _deploy_stale)
requests.register(USE_TOKEN, _make_use_token, _use_token_stale)
requests.register(UNDEPLOY, _undeploy_as_owner, _undeploy_stale)
