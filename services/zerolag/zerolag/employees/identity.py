"""Activating an AI employee: its record, routines, threads, app permissions and knowledge.

The employee's agent id is its project id (as the Assistant's is its own project's). Its app
permissions are exactly the plan's apps: activation (on approval, and on every new plan
version) adds, changes and removes `agent_app_permissions` rows to match, and removing an app
also drops any standing permission for it. It has no standing permissions until the owner
grants one on an approval card.
"""

from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.assistant.models import AssistantThread
from zerolag.autonomy import history
from zerolag.builder.models import PrdVersion, Project
from zerolag.connections.models import AgentAppPermission, StandingPermission
from zerolag.employees.models import Employee, EmployeeRoutine, EmployeeRoutinePerson
from zerolag.employees.plan import EmployeePlan, Routine
from zerolag.ids import new_id
from zerolag.versions import store as versions

ROUTINE_TITLE = "Routine: {name}"


class NotAnEmployee(ValueError):
    """The plan version has no employee plan."""


async def load_plan(db: AsyncSession, project_id: str, version: int) -> EmployeePlan:
    data = await db.scalar(
        select(PrdVersion.data).where(
            PrdVersion.project_id == project_id, PrdVersion.version == version
        )
    )
    plan = (data or {}).get("employee") if isinstance(data, dict) else None
    if not isinstance(plan, dict):
        raise NotAnEmployee("That plan isn't an AI employee's.")
    return EmployeePlan.model_validate(plan)


def routine_title(name: str) -> str:
    return ROUTINE_TITLE.format(name=name)


async def activate(
    db: AsyncSession,
    project: Project,
    prd_version: int,
    *,
    actor: str = "owner",
    actor_id: str | None = None,
    routines_on: bool = True,
) -> Employee:
    """Create or update the employee from plan `prd_version` of `project`. The caller owns the
    project and commits.

    Routines are matched by `key`: an unchanged key keeps its state (cursor, next run, last
    run); a changed schedule is rescheduled (next run cleared for the tick to compute); a
    changed kind also starts its cursor afresh. Dropped routines are deleted (their threads
    and runs stay). The chat thread is created once and each routine gets its own thread.
    The employee's versions follow (`_sync_version`), credited to `actor` (who approved
    the plan: "owner", "editor", "collaborator" or "token"; `actor_id` the co-editor or
    collaborator); closing an improvement made stale by a
    new plan version is the caller's job, after commit. With `routines_on` False (a copy) its
    new routines start off, for the owner to turn on."""
    plan = await load_plan(db, project.id, prd_version)
    owner_id, agent_id = project.owner_id, project.id
    await db.execute(
        insert(Employee)
        .values(
            id=new_id("emp"),
            project_id=agent_id,
            owner_id=owner_id,
            prd_version=prd_version,
            status="active",
        )
        .on_conflict_do_nothing(index_elements=[Employee.project_id])
    )
    # Locked: two activations of one employee run one after the other.
    employee = await db.scalar(
        select(Employee)
        .where(Employee.project_id == agent_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    assert employee is not None and employee.owner_id == owner_id
    previous = employee.prd_version
    employee.prd_version = prd_version
    await _sync_version(db, employee, previous, actor, actor_id)

    if employee.chat_thread_id is None:
        thread = AssistantThread(owner_id=owner_id, title=plan.role.name, agent_id=agent_id)
        db.add(thread)
        await db.flush()
        employee.chat_thread_id = thread.id
    else:
        chat = await db.get(AssistantThread, employee.chat_thread_id)
        if chat is not None:
            chat.title = plan.role.name

    await _sync_routines(db, employee, plan.routines, routines_on)
    await sync_app_permissions(db, owner_id, agent_id, plan)
    if plan.knowledge_bases:
        await attach_knowledge(db, owner_id, agent_id, plan.knowledge_bases)
    await db.flush()
    return employee


async def _sync_version(
    db: AsyncSession,
    employee: Employee,
    previous: int,
    actor: str = "owner",
    actor_id: str | None = None,
) -> None:
    """A new employee gets version 1; a new plan version makes the next version, keeping the
    current version's learned rules. Re-activating the same plan version adds none."""
    current = await versions.current_version(db, employee.project_id)
    if current is None:
        made = await versions.ensure_employee_version(db, employee, actor=actor, actor_id=actor_id)
    elif previous != employee.prd_version:
        made = await versions.add_employee_version(
            db,
            employee.project_id,
            employee.owner_id,
            employee.prd_version,
            current.rules or "",
            "plan",
            actor=actor,
            actor_id=actor_id,
        )
    else:
        return
    # the new version is the one its jobs use from now (the deploy history, which knows the
    # owner's side and the agent's own moves: a personal token's approval is the owner's side)
    moved_by = "agent" if actor == "agent" else "owner"
    await history.record_live(
        db, employee.project_id, employee.owner_id, made.number, None, moved_by
    )


def _limits(routine: Routine) -> dict[str, Any] | None:
    return routine.limits.model_dump(mode="json", by_alias=False) if routine.limits else None


async def _sync_routines(
    db: AsyncSession, employee: Employee, routines: list[Routine], enabled: bool = True
) -> None:
    have = {
        r.key: r
        for r in (
            await db.scalars(
                select(EmployeeRoutine).where(EmployeeRoutine.employee_id == employee.id)
            )
        ).all()
    }
    wanted = {r.key: r for r in routines}
    if gone := [have[k].id for k in have.keys() - wanted.keys()]:
        await db.execute(delete(EmployeeRoutine).where(EmployeeRoutine.id.in_(gone)))
    rows: list[EmployeeRoutine] = []
    for key, plan in wanted.items():
        row = have.get(key)
        if row is None:
            row = EmployeeRoutine(employee_id=employee.id, key=key, enabled=enabled)
            db.add(row)
        else:
            # The owner's state, and each person's who turned it on for themselves.
            people = EmployeeRoutinePerson.routine_id == row.id
            if (row.kind, row.cron, row.timezone) != (plan.kind, plan.cron, plan.timezone):
                row.next_run_at = None  # rescheduled by the tick
                await db.execute(
                    update(EmployeeRoutinePerson).where(people).values(next_run_at=None)
                )
            if row.kind != plan.kind:
                row.cursor_json = None
                await db.execute(
                    update(EmployeeRoutinePerson).where(people).values(cursor_json=None)
                )
        row.name = plan.name
        row.kind = plan.kind
        row.cron = plan.cron
        row.timezone = plan.timezone
        row.instructions = plan.instructions
        row.limits_json = _limits(plan)
        rows.append(row)
    await db.flush()
    threads = {
        t.routine_id: t
        for t in (
            await db.scalars(
                select(AssistantThread).where(
                    AssistantThread.routine_id.in_([r.id for r in rows]),
                    AssistantThread.owner_id == employee.owner_id,
                )
            )
        ).all()
    }
    for row in rows:
        title = routine_title(row.name)
        # The routine's threads of people it is shared with keep its name too.
        await db.execute(
            update(AssistantThread)
            .where(
                AssistantThread.routine_id == row.id,
                AssistantThread.owner_id != employee.owner_id,
            )
            .values(title=title)
        )
        thread = threads.get(row.id)
        if thread is None:
            db.add(
                AssistantThread(
                    owner_id=employee.owner_id,
                    title=title,
                    agent_id=employee.project_id,
                    routine_id=row.id,
                )
            )
        else:
            thread.title = title


async def sync_app_permissions(
    db: AsyncSession, owner_id: str, agent_id: str, plan: EmployeePlan
) -> None:
    """The employee's app permissions are exactly the plan's apps (actions None: every action
    of the app, risky ones still asking). A removed app loses its standing permissions too."""
    wanted = {a.app: a.actions for a in plan.apps}
    have = set(
        (
            await db.scalars(
                select(AgentAppPermission.app).where(AgentAppPermission.agent_id == agent_id)
            )
        ).all()
    )
    if gone := have - wanted.keys():
        await db.execute(
            delete(AgentAppPermission).where(
                AgentAppPermission.agent_id == agent_id, AgentAppPermission.app.in_(gone)
            )
        )
    removed = gone | (
        set(
            (
                await db.scalars(
                    select(StandingPermission.app).where(
                        StandingPermission.owner_id == owner_id,
                        StandingPermission.agent_id == agent_id,
                    )
                )
            ).all()
        )
        - wanted.keys()
    )
    if removed:
        await db.execute(
            delete(StandingPermission).where(
                StandingPermission.owner_id == owner_id,
                StandingPermission.agent_id == agent_id,
                StandingPermission.app.in_(removed),
            )
        )
    for app, actions in wanted.items():
        stmt = insert(AgentAppPermission).values(agent_id=agent_id, app=app, actions=actions)
        await db.execute(
            stmt.on_conflict_do_update(
                index_elements=[AgentAppPermission.agent_id, AgentAppPermission.app],
                set_={"actions": stmt.excluded.actions},
            )
        )


async def attach_knowledge(
    db: AsyncSession, owner_id: str, agent_id: str, names: list[str]
) -> None:
    """Connect the employee to the owner's company knowledge bases of these names (matched
    without regard to case), creating the missing ones, so `knowledge_search` in its jobs
    covers them."""
    from zerolag.knowledge.models import AgentConnection
    from zerolag_knowledge.models import KnowledgeBase

    # One owner's bases are created one at a time (two employees naming the same new base).
    key = f"company_kb:{owner_id}"
    await db.execute(select(func.pg_advisory_xact_lock(func.hashtext(key))))
    bases = (
        await db.scalars(
            select(KnowledgeBase)
            .where(KnowledgeBase.account_id == owner_id, KnowledgeBase.level == "company")
            .order_by(KnowledgeBase.id)
        )
    ).all()
    by_name: dict[str, str] = {}
    for kb in bases:
        by_name.setdefault(kb.name.strip().casefold(), kb.id)
    for name in names:
        kb_id = by_name.get(name.casefold())
        if kb_id is None:
            kb_id = new_id("kb")
            db.add(KnowledgeBase(id=kb_id, account_id=owner_id, name=name, level="company"))
            await db.flush()
            by_name[name.casefold()] = kb_id
        await db.execute(
            insert(AgentConnection)
            .values(agent_id=agent_id, kb_id=kb_id, enabled=True)
            .on_conflict_do_update(index_elements=["agent_id", "kb_id"], set_={"enabled": True})
        )
