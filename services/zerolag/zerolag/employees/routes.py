"""/api/employees: the owner's AI employees, their routines and runs.

Session only, like the Assistant: a model token never reads or drives them. Every row is
scoped to the signed-in owner (another owner's id is "not found"), except:
- a person an AI employee is shared with for use (Level 10) reaches it by its project id:
  its summary, their own chat thread with it (one per person, made on first open), their own
  state of its routines (each off until they turn it on, `PUT /{project_id}/routines/{key}/me`)
  and their own runs, never the owner's thread, routines' state, runs or settings;
- helper mode: a collaborator reads its summary (by project id) and has their own test
  conversation (`/{project_id}/helper-thread`); the owner lists those. Writes are committed
before the response is sent. Chatting with an employee goes through
`POST /api/assistant/threads/{id}/messages` on its chat thread (the job kind follows the
thread's agent id).
"""

from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, StrictBool
from sqlalchemy import func, or_, select, update
from sqlalchemy.dialects.postgresql import insert

from zerolag.accounts.deps import Db, current_user
from zerolag.accounts.models import User
from zerolag.assistant import runtime as jobs
from zerolag.assistant.models import (
    ACTIVE,
    AssistantJob,
    AssistantMessage,
    AssistantThread,
    on_helper_thread,
)
from zerolag.assistant.routes import _job, _latest_job, _msg, session_only
from zerolag.builder.models import PrdVersion, Project
from zerolag.employees import routines, who
from zerolag.employees.identity import routine_title
from zerolag.employees.models import Employee, EmployeeRoutine, EmployeeRoutinePerson
from zerolag.employees.names import employee_name
from zerolag.handoffs.members import Member, _member_from
from zerolag.handoffs.models import CanAsk
from zerolag.http import require_json
from zerolag.outside.models import FROM_OUTSIDE, EmployeeKey, EmployeeTask, PersonalToken
from zerolag.proxy.limits import json_for_collaborator
from zerolag.sharing.access import AgentAccess, OwnerAgent, agent_access

MSG_NOT_FOUND = "That wasn't found."
RUNS_SHOWN = 20

router = APIRouter(
    prefix="/api/employees",
    tags=["employees"],
    dependencies=[Depends(session_only), Depends(require_json)],
)
Owner = Annotated[User, Depends(current_user)]


class EnabledBody(BaseModel):
    enabled: StrictBool


ASKED_PREFIX = "Asked by "


def _caller_in_title(title: str | None) -> str | None:
    """The caller's name as a hand-off thread's title gave it ("Asked by {caller}: …")."""
    if not title or not title.startswith(ASKED_PREFIX) or ": " not in title:
        return None
    return title.removeprefix(ASKED_PREFIX).partition(": ")[0] or None


def _handoff_title(title: str | None, caller: str) -> str:
    """A hand-off thread's title without its "Asked by {caller}: " prefix."""
    exact = f"{ASKED_PREFIX}{caller}: "
    if title and title.startswith(exact):
        return title.removeprefix(exact)
    if not title or not title.startswith(ASKED_PREFIX) or ": " not in title:
        return title or ""
    return title.removeprefix(ASKED_PREFIX).partition(": ")[2]


async def _asked_by(
    db: Any, owner_id: str, handoff_ids: list[str]
) -> dict[str, tuple[str | None, str]]:
    """Each hand-off's caller name (None when the caller was deleted since) and root job id."""
    from zerolag.builder.models import Project
    from zerolag.handoffs import members
    from zerolag.handoffs.models import Handoff

    if not handoff_ids:
        return {}
    rows = (
        await db.execute(
            select(Handoff.id, Handoff.caller_agent_id, Handoff.root_job_id).where(
                Handoff.id.in_(set(handoff_ids)), Handoff.owner_id == owner_id
            )
        )
    ).all()
    callers = {caller for _hid, caller, _root in rows}
    alive = set(
        await db.scalars(
            select(Project.id).where(Project.id.in_(callers), Project.owner_id == owner_id)
        )
    )
    names: dict[str, str | None] = {}
    out = {}
    for hid, caller, root in rows:
        if caller not in names:
            names[caller] = await members.name_of(db, owner_id, caller) if caller in alive else None
        out[hid] = (names[caller], root)
    return out


def _iso(dt: datetime | None) -> str | None:
    return None if dt is None else dt.astimezone(UTC).isoformat().replace("+00:00", "Z")


async def _employee(db: Db, owner: User, employee_id: str, lock: bool = False) -> Employee:
    stmt = select(Employee).where(Employee.id == employee_id, Employee.owner_id == owner.id)
    row = await db.scalar(stmt.with_for_update() if lock else stmt)
    if row is None:
        raise HTTPException(status_code=404, detail=MSG_NOT_FOUND)
    return row


async def _used_by(db: Db, person: User, project_id: str) -> tuple[Employee, who.Access] | None:
    """The AI employee on `project_id` when it is shared with `person` for use (not their own:
    the owner reaches it by its employee id). None without such a share; 409 when the share
    they used it through was withdrawn since."""
    try:
        employee, access = await who.employee_for(db, person, project_id)
    except who.SharedAway:
        raise HTTPException(status_code=409, detail=who.SHARED_AWAY) from None
    except LookupError:
        return None
    return None if access == "owner" else (employee, access)


async def _reach(db: Db, person: User, key: str, lock: bool = False) -> tuple[Employee, who.Access]:
    """The owner's AI employee by its id, or one shared with the person for use by its
    project id. Anyone else: not found."""
    stmt = select(Employee).where(Employee.id == key, Employee.owner_id == person.id)
    row = await db.scalar(stmt.with_for_update() if lock else stmt)
    if row is not None:
        return row, "owner"
    used = await _used_by(db, person, key)
    if used is None:
        raise HTTPException(status_code=404, detail=MSG_NOT_FOUND)
    if lock:
        await db.scalar(select(Employee.id).where(Employee.id == used[0].id).with_for_update())
    return used


def _persons_chat(employee: Employee, person_id: str):
    """The person's live chat thread with the employee: a plain chat, never a routine's, an
    outside task's, a hand-off's or a helper thread."""
    return select(AssistantThread).where(
        AssistantThread.agent_id == employee.project_id,
        AssistantThread.owner_id == person_id,
        AssistantThread.routine_id.is_(None),
        AssistantThread.outside.is_(False),
        AssistantThread.handoff.is_(False),
        AssistantThread.helper_user_id.is_(None),
        AssistantThread.archived_at.is_(None),
    )


async def _owner_email(db: Db, employee: Employee) -> str | None:
    return await db.scalar(select(User.email).where(User.id == employee.owner_id))


async def _name(db: Db, employee: Employee) -> str:
    return await employee_name(db, employee)


def _summary(employee: Employee, name: str, busy: bool) -> dict[str, Any]:
    return {
        "id": employee.id,
        "agent_id": employee.project_id,
        "name": name,
        "status": employee.status,
        "chat_thread_id": employee.chat_thread_id,
        "busy": busy,
    }


async def _routine_threads(db: Db, ids: list[str], owner_id: str) -> dict[str, str]:
    """The routines' threads in `owner_id`'s account (each person has their own)."""
    if not ids:
        return {}
    rows = await db.execute(
        select(AssistantThread.routine_id, AssistantThread.id).where(
            AssistantThread.routine_id.in_(ids), AssistantThread.owner_id == owner_id
        )
    )
    return {rid: tid for rid, tid in rows.all()}


def _routine(row: EmployeeRoutine, thread_id: str | None, poll_s: int) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": row.id,
        "key": row.key,
        "name": row.name,
        "kind": row.kind,
        "enabled": row.enabled,
        "next_run_at": _iso(row.next_run_at),
        "last_run_at": _iso(row.last_run_at),
        "last_outcome": row.last_outcome,
        "last_job_id": row.last_job_id,
        "thread_id": thread_id,
    }
    if row.kind == "schedule":
        out["cron"] = row.cron  # Studio words it ("Every Monday at 8:00"); never shown raw
        out["timezone"] = row.timezone
    else:
        out["check_every_minutes"] = max(1, poll_s // 60)
    return out


def _persons_routine(
    row: EmployeeRoutine, mine: EmployeeRoutinePerson | None, poll_s: int
) -> dict[str, Any]:
    """A routine as a person it is shared with sees it: the plan's routine with their own
    state of it (off, never run, until they turn it on), never the owner's."""
    return {
        **_routine(row, mine.thread_id if mine is not None else None, poll_s),
        "enabled": mine.enabled if mine is not None else False,
        "next_run_at": _iso(mine.next_run_at) if mine is not None else None,
        "last_run_at": _iso(mine.last_run_at) if mine is not None else None,
        "last_outcome": mine.last_outcome if mine is not None else None,
        "last_job_id": mine.last_job_id if mine is not None else None,
    }


async def _plan_routines(db: Db, employee: Employee) -> list[EmployeeRoutine]:
    return list(
        (
            await db.scalars(
                select(EmployeeRoutine)
                .where(EmployeeRoutine.employee_id == employee.id)
                .order_by(EmployeeRoutine.created_at, EmployeeRoutine.key)
            )
        ).all()
    )


async def _busy_agents(db: Db, owner: User) -> set[str]:
    return set(
        (
            await db.scalars(
                select(AssistantJob.agent_id).where(
                    AssistantJob.owner_id == owner.id,
                    AssistantJob.status.in_(ACTIVE),
                    ~on_helper_thread(),  # a collaborator's test isn't the employee at work
                )
            )
        ).all()
    )


async def active_teams(db: Db, owner_id: str) -> dict[str, dict[str, Any]]:
    """The owner's team leads: each employee whose active plan has a `team`, by project id, with
    that team as the plan stores it."""
    rows = await db.execute(
        select(Employee.project_id, PrdVersion.data)
        .join(
            PrdVersion,
            (PrdVersion.project_id == Employee.project_id)
            & (PrdVersion.version == Employee.prd_version),
        )
        .where(Employee.owner_id == owner_id)
    )
    return {
        pid: data["team"]
        for pid, data in rows.all()
        if isinstance(data, dict) and isinstance(data.get("team"), dict)
    }


async def _teams(
    db: Db, owner_id: str, plans: dict[str, dict[str, Any]]
) -> dict[str, dict[str, list[dict[str, Any]]]]:
    """Each lead's members as the list shows them, in the plan's order: an existing agent by its
    id, a drafted member by its key. Members that are gone (deleted, not the owner's, not built,
    never drafted) are left out. One query set for every lead."""
    if not plans:
        return {}
    drafts = {
        (p.team_lead_id, p.team_key): p.id
        for p in await db.scalars(
            select(Project).where(
                Project.team_lead_id.in_(list(plans)),
                Project.team_key.is_not(None),
                Project.owner_id == owner_id,
            )
        )
    }
    refs: dict[str, list[str]] = {}
    for lead, team in plans.items():
        ids: list[str] = []
        for m in team.get("members") or []:
            if not isinstance(m, dict):
                continue
            key, agent_id = m.get("draftKey"), m.get("agentId")
            pid = drafts.get((lead, key)) if isinstance(key, str) else agent_id
            if isinstance(pid, str) and pid != lead and pid not in ids:  # named twice: once
                ids.append(pid)
        refs[lead] = ids
    wanted = {pid for ids in refs.values() for pid in ids}
    projects = (
        await db.scalars(
            select(Project).where(
                Project.id.in_(wanted), Project.owner_id == owner_id, Project.owner_visible()
            )
        )
    ).all()
    found: dict[str, Member] = {}
    for project in projects:
        member = await _member_from(db, project)
        if member is not None:
            found[project.id] = member
    return {
        lead: {
            "members": [
                {
                    "project_id": pid,
                    "name": found[pid].name,
                    "kind": found[pid].kind,
                    "ready": found[pid].ready,
                }
                for pid in ids
                if pid in found
            ]
        }
        for lead, ids in refs.items()
    }


async def _can_ask_counts(db: Db, owner_id: str) -> dict[str, int]:
    """How many agents each of the owner's employees may ask."""
    rows = await db.execute(
        select(CanAsk.employee_project_id, func.count())
        .where(CanAsk.owner_id == owner_id)
        .group_by(CanAsk.employee_project_id)
    )
    return {pid: n for pid, n in rows.all()}


@router.get("")
async def list_employees(db: Db, owner: Owner) -> dict[str, Any]:
    rows = (
        await db.scalars(
            select(Employee).where(Employee.owner_id == owner.id).order_by(Employee.created_at)
        )
    ).all()
    busy = await _busy_agents(db, owner)
    teams = await _teams(db, owner.id, await active_teams(db, owner.id))
    can_ask = await _can_ask_counts(db, owner.id)
    # When each last finished a job, so Studio can mark employees with results the person
    # hasn't opened yet (Studio keeps "last opened" itself).
    finished = dict(
        (
            await db.execute(
                select(AssistantJob.agent_id, func.max(AssistantJob.ended_at))
                .where(
                    AssistantJob.owner_id == owner.id,
                    AssistantJob.agent_id.in_([e.project_id for e in rows]),
                    AssistantJob.status.in_(("done", "error")),
                    ~on_helper_thread(),
                )
                .group_by(AssistantJob.agent_id)
            )
        ).all()
    )
    return {
        "employees": [
            {
                **_summary(e, await _name(db, e), e.project_id in busy),
                "last_result_at": _iso(finished.get(e.project_id)),
                "team": teams.get(e.project_id),
                "can_ask_count": can_ask.get(e.project_id, 0),
            }
            for e in rows
        ]
    }


async def _shared_employee(db: Db, user: User, project_id: str) -> tuple[Employee, AgentAccess]:
    """The AI employee behind `project_id` for a collaborator it is shared with; anything
    else (the owner, a stranger, a plain agent) is not found."""
    try:
        access = await agent_access(project_id, db, user)
    except HTTPException:
        raise HTTPException(status_code=404, detail=MSG_NOT_FOUND) from None
    employee = await db.scalar(
        select(Employee).where(
            Employee.project_id == access.project.id, Employee.owner_id == access.owner.id
        )
    )
    if access.role != "collaborator" or employee is None:
        raise HTTPException(status_code=404, detail=MSG_NOT_FOUND)
    return employee, access


async def _live_helper_thread(
    db: Db, employee: Employee, helper_id: str, lock: bool = False
) -> AssistantThread | None:
    stmt = select(AssistantThread).where(
        AssistantThread.agent_id == employee.project_id,
        AssistantThread.owner_id == employee.owner_id,
        AssistantThread.helper_user_id == helper_id,
        AssistantThread.archived_at.is_(None),
    )
    return await db.scalar(stmt.with_for_update() if lock else stmt)


async def _collaborator_summary(db: Db, user: User, project_id: str) -> dict[str, Any]:
    """What a collaborator sees of a shared AI employee: its summary, never the owner's chat
    thread, routines or runs (those run on the owner's apps)."""
    employee, _access = await _shared_employee(db, user, project_id)
    thread = await _live_helper_thread(db, employee, user.id)
    latest = await _latest_job(db, thread.id) if thread is not None else None
    busy = latest is not None and latest.status in ACTIVE
    return {
        **_summary(employee, await _name(db, employee), busy),
        "chat_thread_id": None,
        "routines": [],
        "runs": [],
    }


@router.get("/{employee_id}")
async def get_employee(employee_id: str, request: Request, db: Db, owner: Owner) -> dict[str, Any]:
    """The owner's AI employee by its id; for a person it is shared with for use, or a
    collaborator (`_collaborator_summary`), by its project id."""
    found = await db.scalar(
        select(Employee.id).where(Employee.id == employee_id, Employee.owner_id == owner.id)
    )
    if found is None:
        used = await _used_by(db, owner, employee_id)
        if used is not None:
            poll_s = int(request.app.state.settings.employee_poll_seconds)
            return await _use_summary(db, owner, *used, poll_s)
        return await _collaborator_summary(db, owner, employee_id)
    employee = await _employee(db, owner, employee_id)
    rows = await _plan_routines(db, employee)
    threads = await _routine_threads(db, [r.id for r in rows], owner.id)
    poll_s = int(request.app.state.settings.employee_poll_seconds)
    runs = await _runs(db, employee, owner.id, {r.id: r.name for r in rows})
    busy = await _busy_agents(db, owner)
    return {
        **_summary(employee, await _name(db, employee), employee.project_id in busy),
        "access": "owner",
        "owner_email": owner.email,
        "routines": [_routine(r, threads.get(r.id), poll_s) for r in rows],
        "runs": runs,
    }


async def _use_summary(
    db: Db, person: User, employee: Employee, access: who.Access, poll_s: int
) -> dict[str, Any]:
    """What a person an AI employee is shared with sees: its summary with their own chat
    thread, their own state of its routines and their own runs, never the owner's."""
    thread = await db.scalar(_persons_chat(employee, person.id))
    busy = employee.project_id in await _busy_agents(db, person)
    rows = await _plan_routines(db, employee)
    mine = {
        r.routine_id: r
        for r in (
            await db.scalars(
                select(EmployeeRoutinePerson).where(
                    EmployeeRoutinePerson.owner_id == person.id,
                    EmployeeRoutinePerson.routine_id.in_([r.id for r in rows]),
                )
            )
        ).all()
    }
    return {
        **_summary(employee, await _name(db, employee), busy),
        "chat_thread_id": thread.id if thread is not None else None,
        "access": access,
        "owner_email": await _owner_email(db, employee),
        "routines": [_persons_routine(r, mine.get(r.id), poll_s) for r in rows],
        "runs": await _runs(db, employee, person.id, {r.id: r.name for r in rows}),
    }


async def _runs(
    db: Db, employee: Employee, person_id: str, names: dict[str, str]
) -> list[dict[str, Any]]:
    """The employee's last runs in the person's account, newest first: jobs on their routines'
    threads (dropped routines' too), outside tasks' and hand-offs' threads."""
    run_threads = (
        await db.execute(
            select(
                AssistantThread.id,
                AssistantThread.routine_id,
                AssistantThread.title,
                AssistantThread.outside,
                AssistantThread.handoff,
            ).where(
                AssistantThread.agent_id == employee.project_id,
                AssistantThread.owner_id == person_id,
                or_(
                    AssistantThread.routine_id.is_not(None),
                    AssistantThread.outside,
                    AssistantThread.handoff,
                ),
            )
        )
    ).all()
    # A hand-off thread is never an outside run, even when its chain started outside.
    by_thread = {
        tid: (rid, title, outside and not handoff)
        for tid, rid, title, outside, handoff in run_threads
    }
    asked = {tid for tid, _rid, _title, _outside, handoff in run_threads if handoff}
    jobs_rows = (
        (
            await db.scalars(
                select(AssistantJob)
                .where(AssistantJob.thread_id.in_(list(by_thread)))
                .order_by(AssistantJob.created_at.desc(), AssistantJob.id.desc())
                .limit(RUNS_SHOWN)
            )
        ).all()
        if by_thread
        else []
    )
    outside_threads = [j.thread_id for j in jobs_rows if by_thread[j.thread_id][2]]
    key_names = (
        dict(
            (
                await db.execute(
                    select(
                        EmployeeTask.thread_id,
                        func.coalesce(EmployeeKey.name, PersonalToken.name),
                    )
                    .outerjoin(EmployeeKey, EmployeeKey.id == EmployeeTask.key_id)
                    .outerjoin(PersonalToken, PersonalToken.id == EmployeeTask.token_id)
                    .where(EmployeeTask.thread_id.in_(outside_threads))
                )
            ).all()
        )
        if outside_threads
        else {}
    )
    asked_by = await _asked_by(
        db, person_id, [j.handoff_id for j in jobs_rows if j.thread_id in asked and j.handoff_id]
    )
    runs = []
    for job in jobs_rows:
        routine_id, title, outside = by_thread[job.thread_id]
        run: dict[str, Any] = {
            "job_id": job.id,
            "routine_id": routine_id,
            "routine_name": (
                FROM_OUTSIDE + (key_names.get(job.thread_id) or "a key")
                if outside
                else names.get(routine_id) or title.removeprefix("Routine: ")
            ),
            "thread_id": job.thread_id,
            "status": job.status,
            "steps": job.steps,
            "spent_usd": str(job.spent_usd),
            "started_at": _iso(job.created_at),
            "ended_at": _iso(job.ended_at),
        }
        if outside:
            run["outside"] = True
            run["title"] = (title or "").removeprefix("From outside: ")
        elif job.thread_id in asked:
            caller, root_job_id = asked_by.get(job.handoff_id or "", (None, None))
            caller = caller or _caller_in_title(title) or "An agent"
            run["routine_name"] = f"Asked by {caller}"
            run["title"] = _handoff_title(title, caller)
            # no hand-off row (deleted since): no task to trace
            run["handoff"] = {"from": caller, "root_job_id": root_job_id}
        if job.error:
            run["error"] = job.error
        runs.append(run)
    return runs


async def _set_status(
    db: Db, owner: User, employee_id: str, status: str, settings: Any = None
) -> dict[str, Any]:
    employee = await _employee(db, owner, employee_id, lock=True)
    paused = False
    if employee.status != status:
        employee.status = status
        if status == "paused":
            # Its work for other agents stops now (the caller hears "stopped"); its own
            # routine runs and chats finish.
            from zerolag.handoffs import lifecycle

            await lifecycle.stop_member(db, owner.id, employee.project_id, settings)
            paused = True
        if status == "active":
            # Resumed: each routine's next time is computed afresh from now (no catch-up
            # for the paused time).
            await db.execute(
                update(EmployeeRoutine)
                .where(EmployeeRoutine.employee_id == employee.id)
                .values(next_run_at=None)
            )
            # The routines people it is shared with turned on for themselves too.
            await db.execute(
                update(EmployeeRoutinePerson)
                .where(
                    EmployeeRoutinePerson.routine_id.in_(
                        select(EmployeeRoutine.id).where(EmployeeRoutine.employee_id == employee.id)
                    )
                )
                .values(next_run_at=None)
            )
    name = await _name(db, employee)
    busy = employee.project_id in await _busy_agents(db, owner)
    out = _summary(employee, name, busy)
    await db.commit()
    if paused:
        # Again once the pause is committed: a hand-off job that started while the first
        # pass ran (its start read the member as active) is found and stopped now.
        from zerolag.handoffs import lifecycle

        await lifecycle.stop_member(db, owner.id, employee.project_id, settings)
        await db.commit()
    return out


@router.post("/{employee_id}/pause")
async def pause(employee_id: str, request: Request, db: Db, owner: Owner) -> dict[str, Any]:
    """New routine runs stop; running ones finish (Stop in the chat stops one). Work it does
    for another agent (a hand-off) stops at once."""
    return await _set_status(db, owner, employee_id, "paused", request.app.state.settings)


@router.post("/{employee_id}/resume")
async def resume(employee_id: str, db: Db, owner: Owner) -> dict[str, Any]:
    return await _set_status(db, owner, employee_id, "active")


@router.get("/{employee_id}/thread")
async def chat_thread(employee_id: str, request: Request, db: Db, owner: Owner) -> dict[str, Any]:
    """The owner's chat thread (by the employee's id), or the chat thread of a person it is
    shared with for use (by its project id), made on their first open."""
    employee, access = await _reach(db, owner, employee_id)
    if access == "owner":
        thread = (
            await db.scalar(
                select(AssistantThread).where(
                    AssistantThread.id == employee.chat_thread_id,
                    AssistantThread.owner_id == owner.id,
                )
            )
            if employee.chat_thread_id
            else None
        )
    else:
        thread = await db.scalar(_persons_chat(employee, owner.id))
        if thread is None:
            # The employee row is locked, so two first opens make one thread.
            await db.scalar(select(Employee.id).where(Employee.id == employee.id).with_for_update())
            thread = await db.scalar(_persons_chat(employee, owner.id))
            if thread is None:
                thread = AssistantThread(owner_id=owner.id, title="", agent_id=employee.project_id)
                db.add(thread)
                await db.flush()
            await db.commit()
    if thread is None:
        raise HTTPException(status_code=404, detail=MSG_NOT_FOUND)
    settings = request.app.state.settings
    rows = (
        await db.scalars(
            select(AssistantMessage)
            .where(AssistantMessage.thread_id == thread.id)
            .order_by(AssistantMessage.created_at, AssistantMessage.id)
        )
    ).all()
    return {
        "id": thread.id,
        "title": thread.title,
        "messages": [_msg(r, settings) for r in rows],
        "job": _job(await _latest_job(db, thread.id)),
    }


NEW_CONVERSATION_BUSY = (
    "Wait for the current job to finish, or stop it, before starting a new conversation."
)


@router.post("/{employee_id}/thread/new", status_code=201)
async def new_conversation(employee_id: str, db: Db, owner: Owner) -> dict[str, str]:
    """Start a fresh chat thread: the current one is archived (it keeps its messages) and the
    new one starts clean, so a chat flagged for outside data stops blocking memory saves."""
    employee, access = await _reach(db, owner, employee_id, lock=True)
    if access == "owner":
        current = (
            await db.scalar(
                select(AssistantThread)
                .where(
                    AssistantThread.id == employee.chat_thread_id,
                    AssistantThread.owner_id == owner.id,
                )
                .with_for_update()
            )
            if employee.chat_thread_id
            else None
        )
    else:  # a person it is shared with: their own thread; the employee row keeps the owner's
        current = await db.scalar(_persons_chat(employee, owner.id).with_for_update())
    if current is not None:
        busy = await db.scalar(
            select(AssistantJob.id)
            .where(AssistantJob.thread_id == current.id, AssistantJob.status.in_(ACTIVE))
            .limit(1)
        )
        if busy is not None:
            raise HTTPException(status_code=409, detail=NEW_CONVERSATION_BUSY)
        current.archived_at = datetime.now(UTC)
        await db.flush()
    thread = AssistantThread(
        owner_id=owner.id,
        title=current.title if current is not None else "",
        agent_id=employee.project_id,
    )
    db.add(thread)
    await db.flush()
    if access == "owner":
        employee.chat_thread_id = thread.id
    out = {"id": thread.id}
    await db.commit()
    return out


# --- a collaborator's own test conversation (helper mode) -----------------------------------


def _thread_view(thread: AssistantThread, rows: list, job: AssistantJob | None, settings) -> dict:
    """A helper thread as its collaborator sees it: the owner's spending refusal never shows
    (only `OWNER_LIMIT_MESSAGE`)."""
    return {
        "id": thread.id,
        "threadId": thread.id,
        "title": thread.title,
        "messages": json_for_collaborator([_msg(r, settings) for r in rows]),
        "job": json_for_collaborator(_job(job)),
    }


async def _new_helper_thread(db: Db, employee: Employee, helper_id: str) -> AssistantThread:
    """A fresh helper thread: owned by the owner's account, never a routine's or an outside
    task's, marked with the collaborator."""
    thread = AssistantThread(
        owner_id=employee.owner_id,
        title="",
        agent_id=employee.project_id,
        helper_user_id=helper_id,
    )
    db.add(thread)
    await db.flush()
    return thread


@router.get("/{project_id}/helper-thread")
async def helper_thread(project_id: str, request: Request, db: Db, user: Owner) -> dict[str, Any]:
    """The collaborator's live test conversation with a shared AI employee (made on first
    use): the same shape as the owner's `GET /{id}/thread`."""
    employee, _access = await _shared_employee(db, user, project_id)
    thread = await _live_helper_thread(db, employee, user.id)
    if thread is None:
        # The employee row is locked, so two first opens make one thread.
        await db.scalar(select(Employee.id).where(Employee.id == employee.id).with_for_update())
        thread = await _live_helper_thread(db, employee, user.id)
        if thread is None:
            thread = await _new_helper_thread(db, employee, user.id)
        await db.commit()
    rows = (
        await db.scalars(
            select(AssistantMessage)
            .where(AssistantMessage.thread_id == thread.id)
            .order_by(AssistantMessage.created_at, AssistantMessage.id)
        )
    ).all()
    out = _thread_view(
        thread, list(rows), await _latest_job(db, thread.id), request.app.state.settings
    )
    await db.commit()
    return out


@router.post("/{project_id}/helper-thread/new", status_code=201)
async def new_helper_conversation(project_id: str, db: Db, user: Owner) -> dict[str, str]:
    """Archive the collaborator's test conversation (kept for the owner) and start a new one."""
    employee, _access = await _shared_employee(db, user, project_id)
    await db.scalar(select(Employee.id).where(Employee.id == employee.id).with_for_update())
    current = await _live_helper_thread(db, employee, user.id, lock=True)
    if current is not None:
        busy = await db.scalar(
            select(AssistantJob.id)
            .where(AssistantJob.thread_id == current.id, AssistantJob.status.in_(ACTIVE))
            .limit(1)
        )
        if busy is not None:
            raise HTTPException(status_code=409, detail=NEW_CONVERSATION_BUSY)
        current.archived_at = datetime.now(UTC)
        await db.flush()
    thread = await _new_helper_thread(db, employee, user.id)
    out = {"id": thread.id}
    await db.commit()
    return out


@router.get("/{project_id}/helper-threads")
async def helper_threads(access: OwnerAgent, db: Db) -> list[dict[str, Any]]:
    """The owner's view of collaborators' test conversations with this AI employee, newest
    first (archived ones and removed collaborators' included). Each opens read-only through
    the thread routes."""
    rows = (
        await db.execute(
            select(AssistantThread, User.email)
            .join(User, User.id == AssistantThread.helper_user_id)
            .where(
                AssistantThread.agent_id == access.project.id,
                AssistantThread.owner_id == access.owner.id,
                AssistantThread.helper_user_id.is_not(None),
            )
            .order_by(AssistantThread.updated_at.desc(), AssistantThread.id.desc())
        )
    ).all()
    return [
        {
            "threadId": t.id,
            "helperEmail": email,
            "updatedAt": _iso(t.updated_at),
            "archived": t.archived_at is not None,
        }
        for t, email in rows
    ]


async def _owned_routine(
    db: Db, owner: User, routine_id: str, *, skip_locked: bool = False
) -> tuple[EmployeeRoutine | None, Employee]:
    """The owner's routine and its employee (404 for anyone else's). With `skip_locked`,
    the routine row is locked, or None while the tick holds it."""
    found = await db.execute(
        select(EmployeeRoutine.id, Employee)
        .join(Employee, Employee.id == EmployeeRoutine.employee_id)
        .where(EmployeeRoutine.id == routine_id, Employee.owner_id == owner.id)
    )
    row = found.first()
    if row is None:
        raise HTTPException(status_code=404, detail=MSG_NOT_FOUND)
    employee = row[1]
    stmt = select(EmployeeRoutine).where(EmployeeRoutine.id == routine_id)
    if skip_locked:
        stmt = stmt.with_for_update(skip_locked=True)
    routine = await db.scalar(stmt.execution_options(populate_existing=True))
    return routine, employee


@router.post("/routines/{routine_id}/run")
async def run_now(routine_id: str, request: Request, db: Db, owner: Owner) -> dict[str, Any]:
    """Run a routine now (a new-mail routine checks for new mail now). Never while its
    previous run is still going."""
    routine, employee = await _owned_routine(db, owner, routine_id, skip_locked=True)
    if routine is None:
        raise HTTPException(status_code=409, detail=routines.RUN_STARTING)
    if employee.status != "active":
        raise HTTPException(status_code=409, detail=jobs.EMPLOYEE_PAUSED)
    try:
        job_id, outcome = await routines.fire(
            request.app, db, routine, employee, datetime.now(UTC), manual=True
        )
    except routines.RoutineBusy as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except jobs.JobRefused as exc:
        status = {
            jobs.TOO_MANY_JOBS: 429,
            jobs.TOO_MANY_WAITING: 429,
            jobs.EMPLOYEE_PAUSED: 409,
            jobs.NO_EMPLOYEE: 404,
        }.get(str(exc), 503)
        raise HTTPException(status_code=status, detail=str(exc)) from exc
    return {"job_id": job_id, "outcome": outcome}


@router.post("/routines/{routine_id}/enabled")
async def set_enabled(
    routine_id: str, request: Request, db: Db, owner: Owner, body: EnabledBody
) -> dict[str, Any]:
    _unlocked, _employee_row = await _owned_routine(db, owner, routine_id)
    routine = await db.scalar(
        select(EmployeeRoutine)
        .where(EmployeeRoutine.id == routine_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    assert routine is not None
    if routine.enabled != body.enabled:
        routine.enabled = body.enabled
        if body.enabled:
            routine.next_run_at = None  # its next time from now
    await db.flush()
    threads = await _routine_threads(db, [routine.id], owner.id)
    out = _routine(
        routine, threads.get(routine.id), int(request.app.state.settings.employee_poll_seconds)
    )
    await db.commit()
    return out


@router.put("/{project_id}/routines/{key}/me")
async def set_mine(
    project_id: str, key: str, request: Request, db: Db, user: Owner, body: EnabledBody
) -> dict[str, Any]:
    """Turn one of a shared AI employee's routines on or off for yourself: it then runs as
    you (your apps, your approvals, your own thread). Only for a person it is shared with for
    use; the owner switches their own with `/routines/{routine_id}/enabled`."""
    used = await _used_by(db, user, project_id)
    if used is None:
        raise HTTPException(status_code=404, detail=MSG_NOT_FOUND)
    employee, _access = used
    routine = await db.scalar(
        select(EmployeeRoutine).where(
            EmployeeRoutine.employee_id == employee.id, EmployeeRoutine.key == key
        )
    )
    if routine is None:
        raise HTTPException(status_code=404, detail=MSG_NOT_FOUND)
    await db.execute(
        insert(EmployeeRoutinePerson)
        .values(routine_id=routine.id, owner_id=user.id, enabled=False)
        .on_conflict_do_nothing()
    )
    # Locked, so two first switches make one thread.
    mine = await db.scalar(
        select(EmployeeRoutinePerson)
        .where(
            EmployeeRoutinePerson.routine_id == routine.id,
            EmployeeRoutinePerson.owner_id == user.id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    assert mine is not None
    if body.enabled:
        if not mine.enabled:
            mine.enabled = True
            mine.next_run_at = None  # its next time from now
        thread_id = (await _routine_threads(db, [routine.id], user.id)).get(routine.id)
        if thread_id is None:
            thread = AssistantThread(
                owner_id=user.id,
                title=routine_title(routine.name),
                agent_id=employee.project_id,
                routine_id=routine.id,
            )
            db.add(thread)
            await db.flush()
            thread_id = thread.id
        mine.thread_id = thread_id
    else:
        mine.enabled = False
    await db.flush()
    out = _persons_routine(routine, mine, int(request.app.state.settings.employee_poll_seconds))
    await db.commit()
    return out
