"""Helpers for changing a built agent: is it one, what plan is approved, is a change waiting."""

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.builder.models import PrdVersion, Project
from zerolag.employees.models import Employee
from zerolag.generate.models import Build
from zerolag.runtime.models import AgentRuntime


async def has_ready_build(db: AsyncSession, project_id: str) -> bool:
    found = await db.scalar(
        select(Build.id)
        .where(Build.project_id == project_id, Build.candidate.is_(False), Build.status == "ready")
        .limit(1)
    )
    return found is not None


async def is_built_agent(db: AsyncSession, project: Project) -> bool:
    """A chat, io or task agent that has built: not an employee, and a ready build exists."""
    if project.status not in ("ready", "build_failed"):
        return False
    employee = await db.scalar(select(Employee.id).where(Employee.project_id == project.id))
    if employee is not None:
        return False
    return await has_ready_build(db, project.id)


async def latest_approved(db: AsyncSession, project_id: str) -> PrdVersion | None:
    return await db.scalar(
        select(PrdVersion)
        .where(PrdVersion.project_id == project_id, PrdVersion.approved_at.is_not(None))
        .order_by(PrdVersion.version.desc())
        .limit(1)
    )


async def waiting_change(db: AsyncSession, project_id: str) -> PrdVersion | None:
    """The latest plan when it is unapproved and an approved one exists before it."""
    latest = await db.scalar(
        select(PrdVersion)
        .where(PrdVersion.project_id == project_id)
        .order_by(PrdVersion.version.desc())
        .limit(1)
    )
    if latest is None or latest.approved_at is not None:
        return None
    return latest if await latest_approved(db, project_id) is not None else None


async def held_for_deploy(db: AsyncSession, project_id: str) -> bool:
    """The deployment runs a build other than the current version's."""
    from zerolag.versions.store import current_build  # store imports the cases module

    runtime = await db.scalar(select(AgentRuntime).where(AgentRuntime.project_id == project_id))
    if runtime is None or runtime.deployed_status != "running":
        return False
    current = await current_build(db, project_id)
    return current is not None and runtime.deployed_build_id != current.id


async def change_view(db: AsyncSession, project: Project, settings: Any) -> dict[str, Any] | None:
    """Where a change to a built agent is, for the chat: waiting for approval, building,
    failed, or built and not deployed yet (checking, stable or unstable); None otherwise."""
    from zerolag.versions.rebuild_check import check_json  # imports the check's run machinery
    from zerolag.versions.store import current_build, current_version

    if not await has_ready_build(db, project.id):
        return None
    runtime = await db.scalar(select(AgentRuntime).where(AgentRuntime.project_id == project.id))
    deployed = runtime is not None and runtime.deployed_status == "running"

    def view(phase: str, **over: Any) -> dict[str, Any]:
        base: dict[str, Any] = {
            "phase": phase,
            "version": None,
            "warnings": [],
            "error": None,
            "checked": False,
            "deployed": deployed,
        }
        return {**base, **over}

    if await waiting_change(db, project.id) is not None:
        return view("waiting")
    latest = await db.scalar(
        select(Build)
        .where(Build.project_id == project.id, Build.candidate.is_(False))
        .order_by(Build.created_at.desc())
        .limit(1)
    )
    current = await current_build(db, project.id)
    if latest is not None and latest.status == "building":
        return view("building")
    if (
        latest is not None
        and latest.status == "build_failed"
        and latest.prd_version > (current.prd_version if current else 0)
    ):
        return view("failed", error=latest.error)
    version = await current_version(db, project.id)
    if (
        project.status != "ready"  # deploy needs a ready agent: never offer one it refuses
        or version is None
        or version.kind != "plan"
        or version.number <= 1
        or version.build_id is None
        or (deployed and runtime is not None and runtime.deployed_build_id == version.build_id)
    ):
        return None
    check = check_json(version, settings)
    if check is not None and check["status"] == "pending" and not settings.rebuild_check_on_build:
        check = None  # checks are off: it never starts
    if check is None or check["status"] == "failed":
        return view("stable", version=version.number)
    if check["status"] in ("pending", "running"):
        return view("checking", version=version.number)
    if check["warnings"]:
        return view("unstable", version=version.number, warnings=check["warnings"], checked=True)
    return view("stable", version=version.number, checked=True)
