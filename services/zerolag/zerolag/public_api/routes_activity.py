"""`/v1` read calls for what an agent did and what the account holds: runs, tasks, approvals,
usage and connections. Each answer is the Studio function's output projected through an
allowlist; transcripts, tool calls, results and events are marked untrusted. Anything that
names or counts agents includes only those in the token's reach. Never a connection's
secret, a key's value or an approval's arguments."""

import re
from typing import Any
from urllib.parse import urlsplit

from fastapi import HTTPException
from sqlalchemy import select

from zerolag.assistant.identity import assistant_project_id
from zerolag.connections import approval_routes
from zerolag.connections import routes as connection_routes
from zerolag.connections.models import AgentAppPermission, Approval, Connection
from zerolag.outside import permissions, tokens
from zerolag.outside.keys import OutsideRefused
from zerolag.proxy.limits import spent_this_month
from zerolag.public_api import views
from zerolag.public_api.core import Ctx, agent, call
from zerolag.public_api.routes_meta import token_cap
from zerolag.runtime import activity
from zerolag.scoped import OwnerScope
from zerolag.usage.summary import usage_summary

BAD_CURSOR = "That page marker isn't valid."
USAGE_DAYS = 30  # the Studio's default window for by-agent spend
_CURSOR = re.compile(activity.CURSOR_PATTERN)
_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")  # the Studio's path pattern, which a direct call skips
APPROVALS_MAX = 100


def _cursor(value: str | None) -> str | None:
    if value is not None and not _CURSOR.fullmatch(value):
        raise OutsideRefused(422, BAD_CURSOR)
    return value


async def _read(ctx: Ctx, run: Any) -> Any:
    """Runs the Studio's activity function; its HTTP errors become plain refusals."""
    await ctx.db.commit()  # hold no connection while the agent answers
    try:
        return await run
    except HTTPException as exc:
        detail = exc.detail if isinstance(exc.detail, str) else activity.UNREADABLE_MESSAGE
        raise OutsideRefused(exc.status_code, detail) from None


@call("GET", "/v1/agents/{project_id}/runs", "list_runs", "read")
async def list_runs(ctx: Ctx, project_id: str) -> dict[str, Any]:
    """The agent's recent runs, newest first, a page at a time."""
    return await list_runs_view(ctx, project_id, cursor=ctx.request.query_params.get("cursor"))


async def list_runs_view(ctx: Ctx, project_id: str, cursor: str | None = None) -> dict[str, Any]:
    access = await agent(ctx, project_id, "owner")
    cursor = _cursor(cursor)
    page = await _read(
        ctx,
        activity.list_runs(ctx.request, access.project, limit=activity.PAGE_DEFAULT, cursor=cursor),
    )
    return {
        "runs": [
            {
                "id": r["id"],
                "status": r["status"],
                "at": r["createdAt"],
                "cost_usd": None,  # an agent's run history keeps no cost for a run
                "steps": len(r["toolCalls"]),
            }
            for r in page["runs"]
        ],
        "next_cursor": page["nextCursor"],
    }


@call("GET", "/v1/agents/{project_id}/runs/{run}", "get_run", "read")
async def get_run(ctx: Ctx, project_id: str, run: str) -> dict[str, Any]:
    """One run of the agent: its transcript and tool calls."""
    return await get_run_view(ctx, project_id, run)


async def get_run_view(ctx: Ctx, project_id: str, run: str) -> dict[str, Any]:
    access = await agent(ctx, project_id, "owner")
    if not _ID.fullmatch(run):
        raise OutsideRefused(404, activity.NO_RUN_MESSAGE)
    row = await _read(ctx, activity.get_run(run, ctx.request, access.project))
    return {
        "id": row["id"],
        "status": row["status"],
        "at": row["createdAt"],
        "cost_usd": None,
        "transcript": views.untrusted(
            {"input": row["input"], "output": row["output"], "error": row["error"]}
        ),
        "tool_calls": views.untrusted(row["toolCalls"]),
    }


@call("GET", "/v1/agents/{project_id}/tasks", "list_tasks", "read")
async def list_tasks(ctx: Ctx, project_id: str) -> dict[str, Any]:
    """The AI employee's recent tasks, newest first, a page at a time."""
    return await list_tasks_view(ctx, project_id, cursor=ctx.request.query_params.get("cursor"))


async def list_tasks_view(ctx: Ctx, project_id: str, cursor: str | None = None) -> dict[str, Any]:
    access = await agent(ctx, project_id, "owner")
    cursor = _cursor(cursor)
    page = await _read(
        ctx,
        activity.list_tasks(
            ctx.request, access.project, limit=activity.PAGE_DEFAULT, cursor=cursor, status=None
        ),
    )
    return {
        "tasks": [
            {
                "id": t["id"],
                "status": t["status"],
                "at": t["createdAt"],
                "cost_usd": t["usage"]["costUsd"],
            }
            for t in page["tasks"]
        ],
        "next_cursor": page["nextCursor"],
    }


@call("GET", "/v1/agents/{project_id}/tasks/{task}", "get_task_detail", "read")
async def get_task_detail(ctx: Ctx, project_id: str, task: str) -> dict[str, Any]:
    """One task of the AI employee: its result and events."""
    return await get_task_detail_view(ctx, project_id, task)


async def get_task_detail_view(ctx: Ctx, project_id: str, task: str) -> dict[str, Any]:
    access = await agent(ctx, project_id, "owner")
    if not _ID.fullmatch(task):
        raise OutsideRefused(404, activity.NO_TASK_MESSAGE)
    row = await _read(ctx, activity.get_task(task, ctx.request, access.project))
    return {
        "id": row["id"],
        "status": row["status"],
        "at": row["createdAt"],
        "cost_usd": row["usage"]["costUsd"],
        "result": views.untrusted(row["result"]),
        "events": views.untrusted(row["events"]),
    }


@call("GET", "/v1/approvals", "list_approvals", "read")
async def list_approvals(ctx: Ctx) -> dict[str, Any]:
    """Recent approvals, waiting or decided, across the agents this token reaches."""
    return await list_approvals_view(ctx)


async def list_approvals_view(ctx: Ctx) -> dict[str, Any]:
    db = ctx.db
    reach = {p.id for p in await tokens.reachable_projects(db, ctx.token)}
    delegate = await assistant_project_id(db, ctx.owner.id)
    if delegate is not None and permissions.has(ctx.token, "delegate"):
        reach.add(delegate)
    if not reach:
        return {"approvals": []}
    await approval_routes._expire_now(db)
    rows = list(
        await db.scalars(
            select(Approval)
            .where(
                Approval.owner_id == ctx.owner.id,
                Approval.agent_id.in_(reach),
            )
            .order_by(Approval.created_at.desc())
            .limit(APPROVALS_MAX)
        )
    )
    names = await approval_routes._agent_names(db, ctx.owner, rows)
    return {
        "approvals": [
            {
                "id": a.id,
                "agent": {"id": a.agent_id, "name": approval_routes._agent_name(a, names)},
                "title": views.untrusted(a.summary),  # the agent wrote it
                "status": a.status,
                "at": approval_routes._iso(a.created_at),
                # who answered it in a token's app (an app named the person), else null
                "decided_via": views.untrusted(a.decided_via) if a.decided_via else None,
            }
            for a in rows
        ]
    }


@call("GET", "/v1/usage", "get_usage", "read")
async def get_usage(ctx: Ctx) -> dict[str, Any]:
    """Your spend today and this month, the caps and spend by agent. `owner_daily_cap_usd`
    (and the older `daily_cap_usd`, the same number) is your account's cap for all spend;
    `token_daily_cap_usd` is this token's own cap (never above yours), as `/v1/me` shows it."""
    return await get_usage_view(ctx)


async def get_usage_view(ctx: Ctx) -> dict[str, Any]:
    from datetime import UTC, datetime

    app = ctx.request.app
    summary = await usage_summary(
        ctx.db, ctx.owner, app.state.catalog, app.state.settings, USAGE_DAYS
    )
    reach = {p.id for p in await tokens.reachable_projects(ctx.db, ctx.token)}
    month = await spent_this_month(ctx.db, ctx.owner.id, datetime.now(UTC), tz=ctx.owner.timezone)
    return {
        "today_usd": summary["today"]["spentUsd"],
        "daily_cap_usd": summary["today"]["capUsd"],  # kept: the owner's, as before
        "owner_daily_cap_usd": summary["today"]["capUsd"],
        "token_daily_cap_usd": float(round(token_cap(ctx), 2)),
        "month_usd": float(round(month, 6)),
        "by_agent_days": USAGE_DAYS,
        "by_agent": [
            {"id": a["projectId"], "usd": a["costUsd"]}
            for a in summary["byAgent"]
            if a["projectId"] in reach
        ],
    }


def _address(url: Any) -> str | None:
    """Scheme, host, port and path only: a URL can carry a key in its userinfo or query."""
    if not isinstance(url, str):
        return None
    try:
        parts = urlsplit(url)
        host = parts.hostname
        port = f":{parts.port}" if parts.port else ""
    except ValueError:
        return None
    if not host or parts.scheme not in ("http", "https"):
        return None
    shown = f"[{host}]" if ":" in host else host
    return f"{parts.scheme}://{shown}{port}{parts.path}"


@call("GET", "/v1/connections", "list_connections", "read")
async def list_connections(ctx: Ctx) -> dict[str, Any]:
    """Your connected apps; details only with read:sensitive."""
    return await list_connections_view(ctx)


async def list_connections_view(ctx: Ctx) -> dict[str, Any]:
    scope = OwnerScope(ctx.db, ctx.owner.id)
    rows = await scope.list(Connection, order_by=Connection.created_at.desc())
    sensitive = permissions.has(ctx.token, "read:sensitive")
    allowed: dict[str, set[str]] = {}
    if sensitive and rows:
        # your own agents' permissions only: a shared agent's are its owner's
        reach = [p.id for p in await tokens.reachable_projects(ctx.db, ctx.token, shared=False)]
        for perm in await ctx.db.scalars(
            select(AgentAppPermission).where(AgentAppPermission.agent_id.in_(reach))
        ):
            allowed.setdefault(perm.app, set()).update(perm.actions or [])
    out = []
    for c in rows:
        shown = connection_routes._dto(c)
        item = views.project({**shown, "name": shown["label"]}, ("id", "app", "name", "status"))
        if sensitive:
            item["account"] = None  # no account label is stored; never the provider's id
            item["actions"] = sorted(allowed.get(c.app, ()))
            if c.provider in ("http", "mcp"):
                item["address"] = _address(
                    (c.config or {}).get("base_url" if c.provider == "http" else "url")
                )
        out.append(item)
    return {"connections": out}
