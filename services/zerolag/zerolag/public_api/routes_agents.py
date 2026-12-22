"""`/v1` read calls for an agent: it, its plan, versions, saved tests, feedback, the latest
improvement and its autonomy. Each answer is the Studio function's output projected through an
allowlist (a field the Studio adds later never reaches `/v1`); text people or apps wrote is
marked untrusted."""

from typing import Any

from fastapi import HTTPException
from sqlalchemy import select

from zerolag.autonomy import routes as autonomy_routes
from zerolag.builder import routes as builder_routes
from zerolag.employees.models import Employee
from zerolag.feedback import routes as feedback_routes
from zerolag.improve import routes as improve_routes
from zerolag.outside import tokens
from zerolag.outside.keys import OutsideRefused
from zerolag.public_api import views
from zerolag.public_api.core import Ctx, agent, call
from zerolag.sharing.access import not_owner
from zerolag.versions import cases as saved
from zerolag.versions import routes as version_routes
from zerolag.versions import runs
from zerolag.versions.models import CaseRun

KINDS = ("chat", "io", "task")
NO_PLAN = "That agent has no plan yet."
BAD_CURSOR = "That page marker isn't valid."
MAX_CURSOR = 100


def _kind(template: Any) -> str:
    """The plan's template as a kind: an AI employee runs jobs, so it is a `task`."""
    if template in KINDS:
        return str(template)
    return "task" if template == "employee" else "chat"


async def _agent_rows(ctx: Ctx, projects: list[Any]) -> list[dict[str, Any]]:
    """The agents' common fields, from the Agents list's rows (Studio's names mapped)."""
    db = ctx.db
    by_id: dict[str, dict[str, Any]] = {}
    for owner_id in dict.fromkeys(p.owner_id for p in projects):  # each owner's own numbers
        theirs = [p for p in projects if p.owner_id == owner_id]
        for row in await builder_routes._rows(db, ctx.owner, theirs, owner_id):
            by_id[row["id"]] = row
    rows = [by_id[p.id] for p in projects]
    ids = [p.id for p in projects]
    employees = set(
        await db.scalars(select(Employee.project_id).where(Employee.project_id.in_(ids)))
    )
    out = []
    for p, row in zip(projects, rows, strict=True):
        plan = await saved.plan_data(db, p.id)
        out.append(
            {
                "id": row["id"],
                "name": row["title"],
                "kind": _kind(plan.get("template") or ("employee" if p.id in employees else "")),
                "employee": p.id in employees,
                "status": row["status"],
                "deployment": row["deployment"],
                "version": row.get("version"),
                "updated_at": row["updatedAt"],
            }
        )
    return out


@call("GET", "/v1/agents", "list_agents", "read")
async def list_agents(ctx: Ctx) -> dict[str, Any]:
    """The agents and AI employees this token reaches: yours and those shared with you."""
    return await list_agents_view(ctx)


async def list_agents_view(ctx: Ctx) -> dict[str, Any]:
    projects = await tokens.reachable_projects(ctx.db, ctx.token)
    return {"agents": await _agent_rows(ctx, projects)}


@call("GET", "/v1/agents/{project_id}", "get_agent", "read")
async def get_agent(ctx: Ctx, project_id: str) -> dict[str, Any]:
    """One agent: its status, deployment, build and team."""
    return await get_agent_view(ctx, project_id)


async def get_agent_view(ctx: Ctx, project_id: str) -> dict[str, Any]:
    access = await agent(ctx, project_id, "use")
    (row,) = await _agent_rows(ctx, [access.project])
    settings = ctx.request.app.state.settings
    # on a shared agent the owner's spending refusals read as the plain sentence
    draft = await builder_routes._draft(ctx.db, access.project, settings, not_owner(access))
    build = draft["build"]
    # the team can name the owner's other agents: only those in the token's reach show
    reach = {p.id for p in await tokens.reachable_projects(ctx.db, ctx.token)}
    lead = draft["teamLead"]
    lead_id = lead["id"] if lead and lead["id"] in reach else None
    members = [m["agentId"] for m in draft["team"] or [] if m.get("agentId") in reach]
    change = draft["change"]
    return {
        **row,
        "build": None if build is None else views.project(build, ("status", "error")),
        "change_waiting": change is not None and change["phase"] == "waiting",
        "team": {"lead": lead_id, "members": members},
    }


@call("GET", "/v1/agents/{project_id}/plan", "get_plan", "read")
async def get_plan(ctx: Ctx, project_id: str) -> dict[str, Any]:
    """The agent's latest plan and whether it is approved."""
    return await get_plan_view(ctx, project_id)


async def get_plan_view(ctx: Ctx, project_id: str) -> dict[str, Any]:
    access = await agent(ctx, project_id, "edit")
    versions = await builder_routes.list_versions(access)
    settings = ctx.request.app.state.settings
    # on a shared agent the owner's spending refusals read as the plain sentence
    draft = await builder_routes._draft(ctx.db, access.project, settings, not_owner(access))
    if not versions or draft["prd"] is None:
        raise OutsideRefused(404, NO_PLAN)
    return {
        "version": versions[0]["version"],
        "approved": versions[0]["approvedAt"] is not None,
        "plan": await _within_reach(ctx, draft["prd"]),
    }


async def _within_reach(ctx: Ctx, plan: dict[str, Any]) -> dict[str, Any]:
    """A copy of the plan naming only agents in the token's reach. A lead's team members
    (`team.members[].agentId`) are the only field that names another agent; one out of reach
    is left out (a member still to be built, `draftKey`, names none and stays)."""
    team = plan.get("team")
    if not isinstance(team, dict) or not team.get("members"):
        return plan
    reach = {p.id for p in await tokens.reachable_projects(ctx.db, ctx.token)}
    members = [m for m in team["members"] if m.get("agentId") is None or m.get("agentId") in reach]
    return {**plan, "team": {**team, "members": members}}


@call("GET", "/v1/agents/{project_id}/versions", "list_versions", "read")
async def list_versions(ctx: Ctx, project_id: str) -> dict[str, Any]:
    """The agent's versions and which one is live."""
    return await list_versions_view(ctx, project_id)


async def list_versions_view(ctx: Ctx, project_id: str) -> dict[str, Any]:
    access = await agent(ctx, project_id, "edit")
    changes = await version_routes._changes(
        access.scope, access.project, ctx.request.app.state.settings
    )
    actors = {c["versionNumber"]: c["actor"] for c in changes["changes"] if c["kind"] == "version"}
    return {
        "versions": [
            {
                "number": v["number"],
                "summary": v["summary"],
                "by": actors.get(v["number"], "owner"),  # "agent": it made the change itself
                "at": v["createdAt"],
                "live": v["number"] == changes["live"],
            }
            for v in changes["versions"]
        ]
    }


WRITING_TESTS = (
    "Zerolag is writing and checking this agent's own tests in the background, after its plan "
    "was approved. It is model spend (about $1 to $2 for an AI employee). Wait for it to end "
    "before you start the next build."
)


@call("GET", "/v1/agents/{project_id}/tests", "list_tests", "read")
async def list_tests(ctx: Ctx, project_id: str) -> dict[str, Any]:
    """The agent's saved tests, how the latest test run went, and `running`: what holds the
    agent's one run slot (`kind` `test_run`, `version_check`, `improvement` or `writing_tests`,
    Zerolag's own test writer after a plan approval, with `about`), or null."""
    return await list_tests_view(ctx, project_id)


async def list_tests_view(ctx: Ctx, project_id: str) -> dict[str, Any]:
    access = await agent(ctx, project_id, "edit")
    listed = await version_routes.list_cases(access, ctx.request)
    cases = [
        {
            "id": c["id"],
            "name": None,  # saved cases have no name of their own; `id` is the stable key
            "input": views.untrusted(c["case"].get("input")),
            "expect": c["case"].get("checks"),
        }
        for c in listed["cases"]
    ]
    # What holds the agent's one run slot right now (a new test run waits for it to end):
    # a test run, a version check, an improvement or Zerolag writing the agent's tests.
    held = await runs.holder(ctx.db, project_id)
    running = None if held is None else {**held, "status": "running"}
    if running is not None and running["kind"] == "writing_tests":
        running["about"] = WRITING_TESTS
    try:
        run = await version_routes.get_latest_run(access, ctx.request)
    except HTTPException:  # no run yet
        return {"cases": cases, "latest_run": None, "running": running}
    row = await ctx.db.get(CaseRun, run["id"])
    finished = run["status"] == "done"  # a running or errored run has no honest tally
    return {
        "cases": cases,
        "running": running,
        "latest_run": {
            "id": run["id"],
            "status": run["status"],
            "passed": run["passed"] if finished else None,
            "failed": run["total"] - run["passed"] if finished else None,
            "at": builder_routes._iso(row.created_at) if row else None,
        },
    }


@call("GET", "/v1/agents/{project_id}/feedback", "list_feedback", "read")
async def list_feedback(ctx: Ctx, project_id: str) -> dict[str, Any]:
    """The agent's feedback inbox, newest first, a page at a time."""
    return await list_feedback_view(ctx, project_id, cursor=ctx.request.query_params.get("cursor"))


async def list_feedback_view(
    ctx: Ctx, project_id: str, cursor: str | None = None
) -> dict[str, Any]:
    access = await agent(ctx, project_id, "edit")
    if cursor is not None and len(cursor) > MAX_CURSOR:
        raise OutsideRefused(422, BAD_CURSOR)
    page = await feedback_routes.list_feedback(
        access, ctx.request, status=None, label=None, cursor=cursor
    )
    return {
        "items": [
            {
                "id": i["id"],
                "rating": i["rating"],
                "status": i["status"],
                "at": i["createdAt"],
                "text": views.untrusted(i["correction"] or i["input"]),
            }
            for i in page["items"]
        ],
        "next_cursor": page["nextCursor"],
    }


@call("GET", "/v1/agents/{project_id}/improvements/latest", "get_improvement", "read")
async def get_improvement(ctx: Ctx, project_id: str) -> dict[str, Any]:
    """The agent's latest improvement and its results."""
    return await get_improvement_view(ctx, project_id)


async def get_improvement_view(ctx: Ctx, project_id: str) -> dict[str, Any]:
    access = await agent(ctx, project_id, "edit")
    latest = (await improve_routes.latest_improvement(access, ctx.request))["improvement"]
    if latest is None:
        return {"improvement": None}
    return {
        "id": latest["id"],
        "status": latest["status"],
        "summary": views.untrusted(latest["sentence"]),  # the improver's model wrote it
        # why a failed improvement stopped: Zerolag's own plain sentence, never a secret
        "error": latest["error"],
        "at": latest["createdAt"],
    }


@call("GET", "/v1/agents/{project_id}/autonomy", "get_autonomy", "read")
async def get_autonomy(ctx: Ctx, project_id: str) -> dict[str, Any]:
    """The agent's autonomy mode and what it has earned."""
    return await get_autonomy_view(ctx, project_id)


async def get_autonomy_view(ctx: Ctx, project_id: str) -> dict[str, Any]:
    access = await agent(ctx, project_id, "owner")
    project, plan = await autonomy_routes._project(access)
    view = await autonomy_routes._view(ctx.request, access.scope, project, plan)
    watch = view["watch"]
    return {
        "mode": view["mode"],  # earned, suggest or off: what `PUT …/autonomy` takes
        # Earned autonomy reaches Automatic; Suggest and Off never act by themselves
        "level": "automatic"
        if view["mode"] == "earned" and view["standing"] == "automatic"
        else "suggest",
        "available": view["available"],
        "watch": None
        if watch is None
        else {
            "version": watch["version"],
            "previous": watch["previous"],
            "kind": watch["kind"],
            "stage": watch["stage"],
            "runs": watch["runs"],
            "runs_needed": watch["runsNeeded"],
            "started_at": watch["startedAt"],
            "shadow": watch["shadow"],
            "canary": watch["canary"],
        },
    }
