"""/api/home: the Home briefing, read only.

What needs the person now, the team's status line, this week's numbers and the recent feed
(the last 7 days), all scoped to the signed-in owner. Session only, like the Assistant: a model
token never reads it. Weeks start Monday 00:00 in the person's time zone (UTC when it is unset
or unknown). Nothing here writes.
"""

from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends
from sqlalchemy import (
    String,
    and_,
    case,
    false,
    func,
    literal,
    or_,
    select,
    true,
    union_all,
)
from sqlalchemy.dialects.postgresql import distinct_on

from zerolag.accounts.deps import Db, current_user
from zerolag.accounts.models import User
from zerolag.assistant.identity import KIND as ASSISTANT_KIND
from zerolag.assistant.identity import SHOWN_NAME as DELEGATE
from zerolag.assistant.identity import assistant_project_id
from zerolag.assistant.models import (
    AssistantJob,
    AssistantMessage,
    AssistantStep,
    AssistantThread,
    on_helper_thread,
)
from zerolag.assistant.routes import asked as _asked
from zerolag.assistant.routes import session_only
from zerolag.autonomy.models import Notice
from zerolag.autonomy.notices import EMAILED
from zerolag.builder.models import Project
from zerolag.builder.roster import waiting_for_owner, week_start
from zerolag.connections import approvals as approval_svc
from zerolag.connections.approvals import DECIDED
from zerolag.connections.models import Approval, Connection
from zerolag.employees.models import Employee
from zerolag.employees.routes import _busy_agents, active_teams
from zerolag.improve.models import Improvement
from zerolag.memory.models import Memory
from zerolag.runtime.models import AgentRuntime
from zerolag.versions import store as versions_store
from zerolag.versions.models import AgentChange, AgentVersion, CaseRun

FEED_SHOWN = 30
NOTICES_SHOWN = 10  # unread notices in "Needs you", newest first
# Emailed, but a report of something done (with Undo), not something to do: in the feed.
REPORTS = ("released",)
NEEDS_NOTICES = tuple(k for k in EMAILED if k not in REPORTS)
# Home's "Recent activity" looks back this far.
FEED_WINDOW = timedelta(days=7)
# A question Delegate asked counts as waiting on the person for this long (Studio's pills on
# the Delegate page look back as far: `delegate-ready.tsx` QUESTION_OPEN_MS).
QUESTION_OPEN = timedelta(days=7)
BROKEN = ("expired", "error")  # a connection that needs reconnecting
# An improvement that is or was a proposal. Its `finished_at` is when it reached review and
# approving leaves it alone; discarding rewrites it (and a failed run can be discarded), so
# discarded rows are left out rather than shown at the wrong time.
PROPOSED = ("review", "approved")

router = APIRouter(prefix="/api/home", tags=["home"], dependencies=[Depends(session_only)])
Owner = Annotated[User, Depends(current_user)]


def _iso(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat().replace("+00:00", "Z")


async def _stopped(db: Db, owner: User) -> list[tuple[str, str]]:
    """(project id, name) of each employee whose latest job ended in an error, by name."""
    latest = (
        select(AssistantJob.agent_id, AssistantJob.status)
        .join(Employee, Employee.project_id == AssistantJob.agent_id)
        .where(
            AssistantJob.owner_id == owner.id,
            Employee.owner_id == owner.id,
            ~on_helper_thread(),  # a collaborator's failed test isn't the employee stopping
        )
        .ext(distinct_on(AssistantJob.agent_id))
        .order_by(AssistantJob.agent_id, AssistantJob.created_at.desc())
        .subquery()
    )
    rows = await db.execute(
        select(latest.c.agent_id, Project.title)
        .join(Project, Project.id == latest.c.agent_id)
        .where(latest.c.status == "error")
        .order_by(Project.title, latest.c.agent_id)
    )
    return [(pid, title) for pid, title in rows.all()]


def _delegate_latest_jobs(owner: User, delegate: str | None) -> Any:
    """Each Delegate task's (thread's) latest job, as a subquery."""
    return (
        select(
            AssistantJob.id,
            AssistantJob.thread_id,
            AssistantJob.status,
            AssistantJob.ended_at,
            AssistantJob.agent_id,
        )
        .where(
            AssistantJob.owner_id == owner.id,
            AssistantJob.agent_id == delegate if delegate else false(),
        )
        .ext(distinct_on(AssistantJob.thread_id))
        .order_by(AssistantJob.thread_id, AssistantJob.created_at.desc(), AssistantJob.id.desc())
        .subquery()
    )


def _finished(latest: Any) -> Any:
    """A task is finished when its latest job ended `done` with a result, not a question."""
    return and_(latest.c.status == "done", ~_asked(latest.c.id))


async def _open_questions(db: Db, owner: User) -> tuple[int, str | None, datetime | None]:
    """(count, newest's thread, newest's time) of Delegate tasks whose latest message (of the
    person's, or a question) is a question asked in the last QUESTION_OPEN: not answered yet.
    An older one no longer counts as waiting on the person."""
    last = (
        select(AssistantMessage.thread_id, AssistantMessage.kind, AssistantMessage.created_at)
        .join(AssistantThread, AssistantThread.id == AssistantMessage.thread_id)
        .where(
            AssistantThread.owner_id == owner.id,
            AssistantThread.agent_id.is_(None),
            AssistantThread.archived_at.is_(None),
            or_(AssistantMessage.role == "user", AssistantMessage.kind == "question"),
        )
        .ext(distinct_on(AssistantMessage.thread_id))
        .order_by(
            AssistantMessage.thread_id,
            AssistantMessage.created_at.desc(),
            AssistantMessage.id.desc(),
        )
        .subquery()
    )
    rows = (
        await db.execute(
            select(last.c.thread_id, last.c.created_at)
            .where(
                last.c.kind == "question",
                last.c.created_at >= datetime.now(UTC) - QUESTION_OPEN,
            )
            .order_by(last.c.created_at.desc(), last.c.thread_id.desc())
        )
    ).all()
    if not rows:
        return 0, None, None
    return len(rows), rows[0][0], rows[0][1]


async def _needs(
    db: Db, owner: User, stopped: list[tuple[str, str]], delegate: str | None
) -> list[dict[str, Any]]:
    needs: list[dict[str, Any]] = []
    # Delegate's (the Assistant's) OKs get their own row: they are answered in its chat.
    # No Assistant yet: every OK is on Approvals (a None here would compare as IS NULL).
    is_delegate = Approval.agent_id == delegate if delegate else false()
    not_delegate = Approval.agent_id.is_distinct_from(delegate) if delegate else true()
    # The cards the person answers: their own (not those routed to a shared connection's
    # approver) and the ones routed to them.
    approvals, delegate_oks = (
        await db.execute(
            select(
                func.count().filter(not_delegate),
                func.count().filter(is_delegate),
            ).where(approval_svc.decider(owner.id), Approval.status == "pending")
        )
    ).one()
    if approvals:
        needs.append(
            {"kind": "approvals", "count": approvals, "agent_id": None, "agent_name": None}
        )
    asks, ask_thread, asked_at = await _open_questions(db, owner)
    if delegate_oks or asks:
        # The task of the newest OK waiting or question asked, so Home opens that task (not
        # whichever runs).
        ok_thread, ok_at = None, None
        if delegate_oks:
            newest = (
                await db.execute(
                    select(AssistantJob.thread_id, Approval.created_at)
                    .select_from(Approval)
                    .join(AssistantStep, AssistantStep.approval_id == Approval.id)
                    .join(AssistantJob, AssistantJob.id == AssistantStep.job_id)
                    .join(AssistantThread, AssistantThread.id == AssistantJob.thread_id)
                    .where(
                        Approval.owner_id == owner.id,
                        approval_svc.decider(owner.id),
                        Approval.status == "pending",
                        is_delegate,
                        AssistantJob.owner_id == owner.id,
                        AssistantThread.archived_at.is_(None),
                    )
                    .order_by(Approval.created_at.desc(), Approval.id.desc())
                    .limit(1)
                )
            ).first()
            if newest is not None:
                ok_thread, ok_at = newest
        thread = ok_thread
        if ask_thread is not None and (ok_at is None or asked_at >= ok_at):
            thread = ask_thread
        needs.append(
            {
                "kind": "delegate",
                "count": delegate_oks + asks,
                "thread_id": thread,
                "asks": asks,
                "oks": delegate_oks,
            }
        )
    proposals = await db.execute(
        select(
            Improvement.project_id,
            Project.title,
            Improvement.candidate_passed,
            Improvement.candidate_total,
        )
        .join(Project, Project.id == Improvement.project_id)
        .where(Improvement.owner_id == owner.id, Improvement.status == "review")
        .ext(distinct_on(Improvement.project_id))
        .order_by(Improvement.project_id, Improvement.created_at.desc())
    )
    for pid, title, passed, total in proposals.all():
        needs.append(
            {
                "kind": "proposal",
                "count": 1,
                "agent_id": pid,
                "agent_name": title,
                "passed": passed,
                "total": total,
            }
        )
    broken = await db.execute(
        select(Connection.app, Connection.label)
        .where(Connection.owner_id == owner.id, Connection.status.in_(BROKEN))
        .order_by(Connection.updated_at.desc(), Connection.id)
    )
    for app, label in broken.all():
        needs.append({"kind": "connection", "count": 1, "app": app, "label": label})
    memories = await db.scalar(
        select(func.count())
        .select_from(Memory)
        .where(Memory.owner_id == owner.id, Memory.status == "waiting")
    )
    if memories:
        needs.append({"kind": "memories", "count": memories})
    for pid, title in stopped:
        needs.append({"kind": "stopped", "count": 1, "agent_id": pid, "agent_name": title})
    # Unread notices that need the person (a rollback, a pause), newest first.
    unread = await db.execute(
        select(Notice, Project.title)
        .outerjoin(Project, (Project.id == Notice.project_id) & (Project.owner_id == owner.id))
        .where(
            Notice.owner_id == owner.id,
            Notice.read_at.is_(None),
            Notice.kind.in_(NEEDS_NOTICES),
        )
        .order_by(Notice.created_at.desc(), Notice.id.desc())
        .limit(NOTICES_SHOWN)
    )
    for notice, title in unread.all():
        needs.append(
            {
                "kind": "notice",
                "count": 1,
                "notice_id": notice.id,
                "notice_kind": notice.kind,
                "agent_id": notice.project_id,
                "agent_name": title,
                "title": notice.title,
                "body": notice.body,
            }
        )
    return needs


async def _team(db: Db, owner: User, stopped: list[tuple[str, str]]) -> dict[str, int]:
    employees = (
        await db.execute(
            select(Employee.project_id, Employee.status).where(Employee.owner_id == owner.id)
        )
    ).all()
    ids = {pid for pid, _ in employees}
    busy = await _busy_agents(db, owner)
    # An employee needs you when it asks for approval, has a proposal or a collaborator's
    # change waiting, or stopped.
    asking = set(
        (
            await db.scalars(
                select(Approval.agent_id).where(
                    approval_svc.decider(owner.id), Approval.status == "pending"
                )
            )
        ).all()
    ) | set(
        (
            await db.scalars(
                select(Improvement.project_id).where(
                    Improvement.owner_id == owner.id, Improvement.status == "review"
                )
            )
        ).all()
    )
    asking |= {pid for pid, _ in stopped}
    asking |= await waiting_for_owner(db, owner.id)  # a collaborator's change to put live
    deployed = await db.scalar(
        select(func.count())
        .select_from(AgentRuntime)
        .where(AgentRuntime.owner_id == owner.id, AgentRuntime.deployed_status == "running")
    )
    return {
        "employees": len(employees),
        "working": len(ids & busy),
        "paused": sum(1 for _, status in employees if status == "paused"),
        "needs_you": len(ids & asking),
        "deployed": deployed or 0,
        "teams": len(await active_teams(db, owner.id)),
    }


async def _week(db: Db, owner: User, since: datetime, delegate: str | None) -> dict[str, Any]:
    # AI employees' finished jobs, joined the way the feed joins them so the card and the
    # feed agree, plus Delegate's tasks: a task is a thread (a reply is another job in it),
    # counted once it has a job that finished `done` this week with a result (a job that ended
    # asking a question didn't finish the work).
    tasks_done = 0
    if delegate:
        tasks_done = await db.scalar(
            select(func.count(func.distinct(AssistantJob.thread_id))).where(
                AssistantJob.owner_id == owner.id,
                AssistantJob.agent_id == delegate,
                AssistantJob.status == "done",
                AssistantJob.ended_at >= since,
                ~_asked(AssistantJob.id),
            )
        )
    jobs_done = await db.scalar(
        select(func.count())
        .select_from(AssistantJob)
        .join(Employee, Employee.project_id == AssistantJob.agent_id)
        .where(
            AssistantJob.owner_id == owner.id,
            Employee.owner_id == owner.id,
            AssistantJob.status == "done",
            AssistantJob.ended_at >= since,
            ~on_helper_thread(),
        )
    )
    # Saved tests across live versions: each agent's latest finished run.
    latest = (
        select(CaseRun.passed, CaseRun.total)
        .where(CaseRun.owner_id == owner.id, CaseRun.status == "done")
        .ext(distinct_on(CaseRun.project_id))
        .order_by(CaseRun.project_id, CaseRun.created_at.desc())
        .subquery()
    )
    passed, total = (
        await db.execute(
            select(
                func.coalesce(func.sum(latest.c.passed), 0),
                func.coalesce(func.sum(latest.c.total), 0),
            )
        )
    ).one()
    changes = dict(
        (
            await db.execute(
                select(AgentChange.kind, func.count())
                .where(
                    AgentChange.owner_id == owner.id,
                    AgentChange.kind.in_(("version", "revert")),
                    AgentChange.created_at >= since,
                )
                .group_by(AgentChange.kind)
            )
        ).all()
    )
    return {
        "since": _iso(since),
        "since_date": since.date().isoformat(),
        "jobs_done": (jobs_done or 0) + (tasks_done or 0),
        "tests_passed": int(passed),
        "tests_total": int(total),
        "versions_approved": changes.get("version", 0),
        "reverts": changes.get("revert", 0),
    }


async def _feed(db: Db, owner: User, since: datetime, delegate: str | None) -> list[dict[str, Any]]:
    """Newest first: employee runs, Delegate's finished tasks, proposals, versions and
    reverts, approvals decided, and the notices that don't need the person (a watch's
    report). A Delegate task's receipt carries its thread and title, an OK decided in a
    Delegate task carries its thread, and a notice its id and title."""
    none = literal(None, String)
    # Each Delegate task's (thread's) latest job: a receipt when it finished `done` with a
    # result (a question is not a finish).
    latest = _delegate_latest_jobs(owner, delegate)
    events = union_all(
        select(
            AssistantJob.ended_at.label("at"),
            case((AssistantJob.status == "done", "job_done"), else_="job_error").label("kind"),
            AssistantJob.agent_id.label("agent_id"),
            none.label("thread_id"),
            none.label("title"),
            none.label("notice_id"),
            none.label("via"),
        )
        .join(Employee, Employee.project_id == AssistantJob.agent_id)
        .where(
            AssistantJob.owner_id == owner.id,
            Employee.owner_id == owner.id,
            AssistantJob.status.in_(("done", "error")),
            AssistantJob.ended_at >= since,
            ~on_helper_thread(),  # a collaborator's test isn't the employee's work
        ),
        select(
            latest.c.ended_at,
            literal("delegate_done"),
            latest.c.agent_id,
            AssistantThread.id,
            AssistantThread.title,
            none,
            none,
        )
        .join(AssistantThread, AssistantThread.id == latest.c.thread_id)
        .where(
            AssistantThread.owner_id == owner.id,
            _finished(latest),
            latest.c.ended_at >= since,
        ),
        select(
            Improvement.finished_at,
            literal("proposal"),
            Improvement.project_id,
            none,
            none,
            none,
            none,
        ).where(
            Improvement.owner_id == owner.id,
            Improvement.status.in_(PROPOSED),
            Improvement.finished_at >= since,
        ),
        select(
            AgentChange.created_at,
            AgentChange.kind,
            AgentChange.project_id,
            none,
            none,
            none,
            none,
        ).where(
            AgentChange.owner_id == owner.id,
            AgentChange.kind.in_(("version", "revert")),
            AgentChange.created_at >= since,
        ),
        select(
            Approval.decided_at,
            case((Approval.status == "rejected", "approval_rejected"), else_="approval_approved"),
            Approval.agent_id,
            # Delegate's OKs carry their task's thread; employees' never do.
            (
                select(AssistantJob.thread_id)
                .join(AssistantStep, AssistantStep.job_id == AssistantJob.id)
                .where(
                    AssistantStep.approval_id == Approval.id,
                    AssistantJob.owner_id == owner.id,
                    Approval.agent_id == delegate if delegate else false(),
                )
                .limit(1)
                .correlate(Approval)
                .scalar_subquery()
            ),
            none,
            none,
            # the app it was answered in ("{token} · {person}"), when not in Zerolag
            Approval.decided_via,
        ).where(
            Approval.owner_id == owner.id,
            Approval.status.in_(DECIDED),
            Approval.decided_at >= since,
        ),
        select(
            Notice.created_at,
            literal("notice"),
            Notice.project_id,
            none,
            Notice.title,
            Notice.id,
            none,
        ).where(
            Notice.owner_id == owner.id,
            Notice.kind.not_in(NEEDS_NOTICES),
            Notice.created_at >= since,
        ),
    ).subquery()
    name = case((Project.kind == ASSISTANT_KIND, DELEGATE), else_=Project.title)
    rows = await db.execute(
        select(
            events.c.at,
            events.c.kind,
            events.c.agent_id,
            name,
            events.c.thread_id,
            events.c.title,
            events.c.notice_id,
            events.c.via,
        )
        .outerjoin(Project, (Project.id == events.c.agent_id) & (Project.owner_id == owner.id))
        .order_by(events.c.at.desc(), events.c.kind)
        .limit(FEED_SHOWN)
    )
    items = [
        {
            "at": _iso(at),
            "kind": kind,
            "agent_id": agent_id,
            "agent_name": agent_name,
            "thread_id": thread_id,
            "title": title,
            "notice_id": notice_id,
            "decided_via": via,
        }
        for at, kind, agent_id, agent_name, thread_id, title, notice_id, via in rows.all()
    ]
    await _notice_details(db, items)
    return items


async def _notice_details(db: Db, items: list[dict[str, Any]]) -> None:
    """A notice in the feed gets its `notice_kind`, and `undo_to`: for a release the agent
    made by itself that is still its current version, the version it was released over
    (Undo goes back to it); otherwise None."""
    ids = [i["notice_id"] for i in items if i["notice_id"]]
    found = (
        {n.id: n for n in await db.scalars(select(Notice).where(Notice.id.in_(ids)))} if ids else {}
    )
    for item in items:
        notice = found.get(item["notice_id"]) if item["notice_id"] else None
        if notice is None:
            continue
        item["notice_kind"] = notice.kind
        item["undo_to"] = (
            await _undo_to(db, notice) if notice.kind in REPORTS and notice.project_id else None
        )


async def _undo_to(db: Db, notice: Notice) -> int | None:
    released = await db.scalar(
        select(Improvement)
        .where(
            Improvement.project_id == notice.project_id,
            Improvement.status == "approved",
            Improvement.released_by == "agent",
            Improvement.approved_at <= notice.created_at,
        )
        .order_by(Improvement.approved_at.desc())
        .limit(1)
    )
    if released is None or released.version_number is None:
        return None
    current = await versions_store.current_version(db, str(notice.project_id))
    base = await db.get(AgentVersion, released.base_version_id)
    if current is None or base is None or current.number != released.version_number:
        return None
    return base.number


@router.get("")
async def home(db: Db, owner: Owner) -> dict[str, Any]:
    now = datetime.now(UTC)
    since = week_start(owner.timezone, now)
    stopped = await _stopped(db, owner)
    delegate = await assistant_project_id(db, owner.id)
    return {
        "needs": await _needs(db, owner, stopped, delegate),
        "team": await _team(db, owner, stopped),
        "week": await _week(db, owner, since, delegate),
        "feed": await _feed(db, owner, now - FEED_WINDOW, delegate),
    }
