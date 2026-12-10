"""Versions and the Changes list: reads and writes on the caller's session (no commit)."""

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.builder.models import Project
from zerolag.generate.models import Build
from zerolag.versions import cases as saved
from zerolag.versions.cases import CaseRefused, copy_build_cases
from zerolag.versions.models import AgentChange, AgentVersion, SavedCase

TEMPLATE_SUMMARY = "Rebuilt on the latest template."


def plan_summary(prd_version: int, rules_kept: bool = False) -> str:
    if rules_kept:
        return f"Built from plan version {prd_version} (learned rules kept)."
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


async def add_saved_case(
    db: AsyncSession,
    settings: Any,
    project: Project,
    owner_id: str,
    source: str,
    case: dict[str, Any],
    summary: str,
) -> SavedCase:
    """Add one valid case to the agent's saved set and note it in the Changes list. Locks the
    project row so the cap and the duplicate check hold; raises `CaseRefused` (a plain sentence)
    when the set is full or already has the case. The caller commits."""
    await db.refresh(project, with_for_update=True)
    if await saved.count(db, project.id) >= saved.MAX_SAVED_CASES:
        raise CaseRefused(saved.OVER_CAP)
    if await saved.find_by_hash(db, project.id, saved.case_hash(case)) is not None:
        raise CaseRefused(saved.DUPLICATE)
    row = await saved.add_case(db, settings, project.id, owner_id, source, case)
    await record_change(db, project.id, owner_id, "case_added", summary)
    return row


async def add_version(
    db: AsyncSession,
    build: Build,
    kind: str,
    settings: Any,
    summary: str | None = None,
    copy_cases: bool = True,
) -> AgentVersion:
    """Make a ready build the project's next version, note it in the Changes list, clear the
    pin and copy the build's own test cases into the saved set. The caller holds the
    transaction that marks the build ready, with the build's files already added. `summary`
    replaces the kind's default text (an `improve` version always passes one). An improvement
    passes `copy_cases=False`: its candidate carries the base build's cases, and a case the
    owner removed or edited in the saved set must not come back."""
    number = (
        await db.scalar(
            select(func.coalesce(func.max(AgentVersion.number), 0)).where(
                AgentVersion.project_id == build.project_id
            )
        )
    ) or 0
    if summary is None:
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
    if copy_cases:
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
