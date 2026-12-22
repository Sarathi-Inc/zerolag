"""Versions and the Changes list: reads and writes on the caller's session (no commit)."""

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.autonomy.models import AgentAutonomy
from zerolag.builder.models import PrdVersion, Project
from zerolag.employees.models import Employee
from zerolag.generate.models import Build
from zerolag.versions import cases as saved
from zerolag.versions.cases import CaseRefused, copy_build_cases
from zerolag.versions.models import AgentChange, AgentVersion, SavedCase

TEMPLATE_SUMMARY = "Rebuilt on the latest template."


def plan_summary(prd_version: int, rules_kept: bool = False) -> str:
    if rules_kept:
        return f"Built from plan version {prd_version} (learned rules kept)."
    return f"Built from plan version {prd_version}."


# Actors whose Changes lines name the person (`AgentChange.actor_id`): a co-editor's personal
# token ("token" with an id) is named too; the owner's own token never has one.
PERSON_ACTORS = ("editor", "collaborator", "token")


async def record_change(
    db: AsyncSession,
    project_id: str,
    owner_id: str,
    kind: str,
    summary: str,
    version_number: int | None = None,
    actor: str = "owner",
    reason: str | None = None,
    actor_id: str | None = None,
) -> AgentChange:
    """One Changes line; `actor` "agent" when Zerolag did it by itself (with its `reason`).
    `actor_id`: the co-editor or collaborator who did it (kept only for those actors)."""
    change = AgentChange(
        project_id=project_id,
        owner_id=owner_id,
        kind=kind,
        summary=summary[:300],
        version_number=version_number,
        actor=actor,
        actor_id=actor_id if actor in PERSON_ACTORS else None,
        reason=reason,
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
    summary: str | None,
    pool: str | None = None,
    actor: str = "owner",
    actor_id: str | None = None,
) -> SavedCase:
    """Add one valid case to the agent's saved set and note it in the Changes list (not when
    `summary` is None: the caller notes a batch once). Locks the
    project row so the cap and the duplicate check hold; raises `CaseRefused` (a plain sentence)
    when the set is full or already has the case. `pool` defaults by `cases.pool_for`;
    `actor` is who added it (its Changes line). The caller commits."""
    await db.refresh(project, with_for_update=True)
    if await saved.count(db, project.id) >= saved.MAX_SAVED_CASES:
        raise CaseRefused(saved.OVER_CAP)
    if await saved.find_by_hash(db, project.id, saved.case_hash(case)) is not None:
        raise CaseRefused(saved.DUPLICATE)
    row = await saved.add_case(db, settings, project.id, owner_id, source, case, pool)
    if summary is not None:
        await record_change(
            db, project.id, owner_id, "case_added", summary, actor=actor, actor_id=actor_id
        )
    return row


async def _last_number(db: AsyncSession, project_id: str) -> int:
    return (
        await db.scalar(
            select(func.coalesce(func.max(AgentVersion.number), 0)).where(
                AgentVersion.project_id == project_id
            )
        )
    ) or 0


async def default_autonomy(db: AsyncSession, project_id: str, owner_id: str) -> None:
    """The agent's autonomy row with the defaults (mode Earned, standing Suggest) when it has
    none, so the watcher sees it from its first version. The caller commits."""
    await db.execute(
        insert(AgentAutonomy)
        .values(project_id=project_id, owner_id=owner_id)
        .on_conflict_do_nothing(index_elements=[AgentAutonomy.project_id])
    )


async def add_version(
    db: AsyncSession,
    build: Build,
    kind: str,
    settings: Any,
    summary: str | None = None,
    copy_cases: bool = True,
    *,
    actor: str = "owner",
    reason: str | None = None,
    actor_id: str | None = None,
) -> AgentVersion:
    """Make a ready build the project's next version, note it in the Changes list, clear the
    pin and copy the build's own test cases into the saved set. The caller holds the
    transaction that marks the build ready, with the build's files already added. `summary`
    replaces the kind's default text (an `improve` version always passes one). An improvement
    passes `copy_cases=False`: its candidate carries the base build's cases, and a case the
    owner removed or edited in the saved set must not come back."""
    number = await _last_number(db, build.project_id)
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
        db,
        build.project_id,
        build.owner_id,
        "version",
        summary,
        version_number=version.number,
        actor=actor,
        reason=reason,
        actor_id=actor_id,
    )
    project = await db.get(Project, build.project_id)
    if project is not None:
        project.current_version_id = None
    if copy_cases:
        await copy_build_cases(db, settings, build)
    plan = await db.scalar(
        select(PrdVersion.data).where(
            PrdVersion.project_id == build.project_id, PrdVersion.version == build.prd_version
        )
    )
    if isinstance(plan, dict) and plan.get("template") in saved.AGENT_TEMPLATES:
        await default_autonomy(db, build.project_id, build.owner_id)
    return version


async def add_employee_version(
    db: AsyncSession,
    project_id: str,
    owner_id: str,
    prd_version: int,
    rules: str,
    kind: str,
    summary: str | None = None,
    *,
    actor: str = "owner",
    reason: str | None = None,
    actor_id: str | None = None,
) -> AgentVersion:
    """Make plan `prd_version` with learned `rules` an AI employee's next version (it is never
    built), note it in the Changes list and clear the pin. No test cases are copied: an
    employee has no build. The caller commits."""
    if summary is None:
        summary = plan_summary(prd_version, rules_kept=bool(rules.strip()))
    version = AgentVersion(
        project_id=project_id,
        owner_id=owner_id,
        number=await _last_number(db, project_id) + 1,
        prd_version=prd_version,
        rules=rules,
        kind=kind,
        summary=summary,
    )
    db.add(version)
    await db.flush()
    await record_change(
        db,
        project_id,
        owner_id,
        "version",
        summary,
        version_number=version.number,
        actor=actor,
        reason=reason,
        actor_id=actor_id,
    )
    project = await db.get(Project, project_id)
    if project is not None:
        project.current_version_id = None
    await default_autonomy(db, project_id, owner_id)
    return version


async def ensure_employee_version(
    db: AsyncSession, employee: Employee, *, actor: str = "owner", actor_id: str | None = None
) -> AgentVersion:
    """The employee's current version; an employee made before employees had versions (or
    activated just now, by `actor`) gets version 1 now, on the plan version it runs, with no
    learned rules. The caller commits."""
    version = await current_version(db, employee.project_id)
    if version is not None:
        return version
    return await add_employee_version(
        db,
        employee.project_id,
        employee.owner_id,
        employee.prd_version,
        "",
        "plan",
        actor=actor,
        actor_id=actor_id,
    )


async def employee_rules(db: AsyncSession, project_id: str) -> str:
    """The current version's learned rules; "" when there is no version or no rules."""
    version = await current_version(db, project_id)
    return (version.rules or "") if version is not None else ""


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
    """The current version's build; None when there is none or it is an AI employee's."""
    version = await current_version(db, project_id)
    if version is None or version.build_id is None:
        return None
    return await db.get(Build, version.build_id)


async def list_changes(db: AsyncSession, project_id: str) -> list[AgentChange]:
    rows = await db.scalars(
        select(AgentChange)
        .where(AgentChange.project_id == project_id)
        .order_by(AgentChange.created_at.desc(), AgentChange.id.desc())
    )
    return list(rows)
