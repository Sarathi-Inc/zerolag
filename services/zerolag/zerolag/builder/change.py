"""Helpers for changing a built agent: is it one, what plan is approved, is a change waiting."""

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
