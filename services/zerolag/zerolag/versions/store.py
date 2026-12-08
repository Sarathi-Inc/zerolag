"""Versions and the Changes list: reads and writes on the caller's session (no commit)."""

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.builder.models import Project
from zerolag.generate.models import Build
from zerolag.versions.cases import copy_build_cases
from zerolag.versions.models import AgentChange, AgentVersion

TEMPLATE_SUMMARY = "Rebuilt on the latest template."


def plan_summary(prd_version: int) -> str:
    return f"Built from plan version {prd_version}."


async def record_change(
    db: AsyncSession,
    project_id: str,
    owner_id: str,
    kind: str,
    summary: str,
    version_number: int | None = None,
) -> AgentChange:
    change = AgentChange(
        project_id=project_id,
        owner_id=owner_id,
        kind=kind,
        summary=summary[:300],
        version_number=version_number,
    )
    db.add(change)
    await db.flush()
    return change


async def add_version(
    db: AsyncSession, build: Build, kind: str, settings: Any = None
) -> AgentVersion:
    """Make a ready build the project's next version, note it in the Changes list, clear the
    pin and copy the build's own test cases into the saved set. The caller holds the
    transaction that marks the build ready, with the build's files already added."""
    number = (
        await db.scalar(
            select(func.coalesce(func.max(AgentVersion.number), 0)).where(
                AgentVersion.project_id == build.project_id
            )
        )
    ) or 0
    summary = TEMPLATE_SUMMARY if kind == "template" else plan_summary(build.prd_version)
    version = AgentVersion(
        project_id=build.project_id,
        owner_id=build.owner_id,
        number=number + 1,
        build_id=build.id,
        kind=kind,
        summary=summary,
    )
    db.add(version)
    await db.flush()
    await record_change(
        db, build.project_id, build.owner_id, "version", summary, version_number=version.number
    )
    project = await db.get(Project, build.project_id)
    if project is not None:
        project.current_version_id = None
    await copy_build_cases(db, settings, build)
    return version


async def current_version(db: AsyncSession, project_id: str) -> AgentVersion | None:
    """The pinned version, else the latest."""
    pinned = await db.scalar(
        select(AgentVersion)
        .join(Project, Project.current_version_id == AgentVersion.id)
        .where(Project.id == project_id, AgentVersion.project_id == project_id)
    )
    if pinned is not None:
        return pinned
    return await db.scalar(
        select(AgentVersion)
        .where(AgentVersion.project_id == project_id)
        .order_by(AgentVersion.number.desc())
        .limit(1)
    )


async def current_build(db: AsyncSession, project_id: str) -> Build | None:
    version = await current_version(db, project_id)
    return await db.get(Build, version.build_id) if version is not None else None


async def list_changes(db: AsyncSession, project_id: str) -> list[AgentChange]:
    rows = await db.scalars(
        select(AgentChange)
        .where(AgentChange.project_id == project_id)
        .order_by(AgentChange.created_at.desc(), AgentChange.id.desc())
    )
    return list(rows)
