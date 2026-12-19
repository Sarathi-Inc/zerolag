"""/api/assistant: the Assistant's chat threads, their messages and jobs.

Session only: a model token never reads or drives the chat. Every row is scoped to the
signed-in owner, except a helper thread: the collaborator testing that AI employee reaches it
too (`_thread`), and its owner only reads it. Message bodies are stored encrypted and decrypted here for the owner.
Writes are committed before a job starts and before the response is sent.
"""

from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, StringConstraints
from sqlalchemy import and_, delete, exists, func, or_, select
from sqlalchemy.dialects.postgresql import distinct_on

from zerolag.accounts.deps import Db, current_user
from zerolag.accounts.models import User
from zerolag.assistant import handoff
from zerolag.assistant import runtime as jobs
from zerolag.assistant import steps as step_words
from zerolag.assistant.identity import assistant_project_id
from zerolag.assistant.models import (
    ACTIVE,
    AssistantJob,
    AssistantMessage,
    AssistantStep,
    AssistantThread,
    message_text,
)
from zerolag.http import require_json
from zerolag.outside.models import FROM_OUTSIDE, EmployeeTask, PersonalToken

MSG_SESSION_ONLY = "Only you can use Delegate."
MSG_NOT_FOUND = "That wasn't found."
MSG_BUSY = jobs.THREAD_BUSY
MSG_ROUTINE_THREAD = "This thread shows a routine's runs. Ask in the chat instead."
MSG_OUTSIDE_THREAD = "This thread shows a task from outside Zerolag. Ask in the chat instead."
MSG_HANDOFF_THREAD = "This thread shows work another agent handed over. Ask in the chat instead."
MSG_ARCHIVED = "This conversation was closed. Reload to continue in the new one."
MSG_HELPER_THREAD = "This is a collaborator's test conversation."
MSG_EMPLOYEE_PAUSED = "This AI employee is paused."
JOB_KIND = "assistant"
EMPLOYEE_JOB_KIND = "employee"  # a thread with an agent id is an AI employee's
CONTEXT_CAP = 20_000
TITLE_MAX = 60

UserText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=8000)]


async def session_only(request: Request) -> None:
    auth = request.headers.get("authorization", "").strip().lower()
    if request.headers.get("x-api-key") is not None or auth.startswith("bearer zlm_"):
        raise HTTPException(status_code=403, detail=MSG_SESSION_ONLY)


router = APIRouter(
    prefix="/api/assistant",
    tags=["assistant"],
    dependencies=[Depends(session_only), Depends(require_json)],
)
Owner = Annotated[User, Depends(current_user)]


class MessageBody(BaseModel):
    message: UserText
    # Only `POST /threads` reads it: a private chat has no memory block, tools or saves.
    private: bool = False


def _iso(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _title_of(text: str) -> str:
    text = " ".join(text.split())
    return f"{text[: TITLE_MAX - 3]}..." if len(text) > TITLE_MAX else text


def _msg(row: AssistantMessage, settings: Any) -> dict[str, Any]:
    return {
        "id": row.id,
        "role": row.role,
        "kind": row.kind,
        "body": jobs.unseal(row.body_json, settings) or {},
        "created_at": _iso(row.created_at),
        # the job that posted it (null for the owner's own turns): an employee's answer is
        # rated by it
        "job_id": row.job_id,
    }


def _usd(value: Decimal | None) -> str:
    return f"{Decimal(value or 0):.2f}"


def _job(job: AssistantJob | None) -> dict[str, Any] | None:
    if job is None:
        return None
    out: dict[str, Any] = {
        "id": job.id,
        "status": job.status,
        "steps": job.steps,
        "spent_usd": _usd(job.spent_usd),
        "active_seconds": job.active_seconds or 0.0,
        "started_at": _iso(job.created_at),
        "ended_at": _iso(job.ended_at) if job.ended_at else None,
    }
    if job.error:
        out["error"] = job.error
    return out


async def _helps(db: Db, user: User, thread: AssistantThread) -> bool:
    """Whether `user` is the collaborator of this helper thread and still shares its AI
    employee (removed, the owner disabled or the agent gone: no)."""
    from zerolag.sharing.access import agent_access

    if thread.helper_user_id is None or thread.helper_user_id != user.id or not thread.agent_id:
        return False
    try:
        access = await agent_access(thread.agent_id, db, user)
    except HTTPException:
        return False
    return access.role == "collaborator" and access.owner.id == thread.owner_id


async def still_reaches(db: Db, user: User, thread: AssistantThread) -> None:
    """A person's own thread on someone else's AI employee (a shared one, or a member reached
    through a shared lead) is theirs only while they still reach it, checked on every read:
    someone who left the organisation (or never had it) finds nothing, and a colleague whose
    share was withdrawn is told so (409). Threads on their own agents, or on none, pass."""
    from zerolag.builder.models import Project
    from zerolag.employees import who

    if thread.owner_id != user.id or not thread.agent_id:
        return
    project = await db.get(Project, thread.agent_id)
    if project is None or project.owner_id == user.id or await who.reaches(db, user, project):
        return
    try:
        await who.employee_for(db, user, project.id)
    except who.SharedAway:
        raise HTTPException(status_code=409, detail=who.SHARED_AWAY) from None
    except LookupError:
        pass
    raise HTTPException(status_code=404, detail=MSG_NOT_FOUND)


async def _thread(db: Db, user: User, thread_id: str, lock: bool = False) -> AssistantThread:
    """A thread the signed-in person may see: their own (on someone else's AI employee, only
    while they still reach it: `still_reaches`), or the helper thread they test an AI
    employee in (owned by its owner's account). Anything else is not found."""
    stmt = select(AssistantThread).where(AssistantThread.id == thread_id)
    row = await db.scalar(stmt.with_for_update() if lock else stmt)
    if row is None or (row.owner_id != user.id and not await _helps(db, user, row)):
        raise HTTPException(status_code=404, detail=MSG_NOT_FOUND)
    await still_reaches(db, user, row)
    return row


async def _paused(db: Db, thread: AssistantThread) -> bool:
    from zerolag.employees.models import Employee

    # By the project alone: the thread's owner may be someone the employee is shared with.
    status = await db.scalar(select(Employee.status).where(Employee.project_id == thread.agent_id))
    return status == "paused"


async def _job_thread(db: Db, user: User, job_id: str) -> AssistantJob:
    """A job on a thread the signed-in person may see (`_thread`), else not found."""
    job = await db.scalar(select(AssistantJob).where(AssistantJob.id == job_id))
    if job is None:
        raise HTTPException(status_code=404, detail=MSG_NOT_FOUND)
    await _thread(db, user, job.thread_id)
    return job


async def _latest_job(db: Db, thread_id: str) -> AssistantJob | None:
    return await db.scalar(
        select(AssistantJob)
        .where(AssistantJob.thread_id == thread_id)
        .order_by(AssistantJob.created_at.desc(), AssistantJob.id.desc())
        .limit(1)
    )


async def _context(db: Db, settings: Any, thread_id: str) -> list[tuple[str, str]]:
    """The thread's earlier text, plan, question and result messages as (role, text) turns: the
    person's own messages are `user`, everything the Assistant wrote is `assistant`, so text
    an earlier job wrote never reads as the person's words. The newest are kept within
    CONTEXT_CAP characters (the oldest kept one cut from its start)."""
    rows = (
        await db.scalars(
            select(AssistantMessage)
            .where(
                AssistantMessage.thread_id == thread_id,
                AssistantMessage.kind.in_(("text", "plan", "question", "result")),
            )
            .order_by(AssistantMessage.created_at, AssistantMessage.id)
        )
    ).all()
    turns: list[tuple[str, str]] = []
    for r in rows:
        text = message_text(r.kind, jobs.unseal(r.body_json, settings) or {})
        if text:
            turns.append(("user" if r.role == "user" else "assistant", text))
    kept: list[tuple[str, str]] = []
    room = CONTEXT_CAP
    for role, text in reversed(turns):
        if room <= 0:
            break
        kept.append((role, text[-room:]))
        room -= len(text)
    kept.reverse()
    return kept


EARLIER_CUT = "(Earlier messages in this conversation are not shown.)"


def _first_message(context: list[tuple[str, str]], text: str) -> list[dict]:
    """The job's first messages: the earlier turns with their real roles (consecutive turns
    of one role joined, starting with a user turn), then the person's new request."""
    turns = [*context, ("user", text)]
    if turns[0][0] != "user":
        turns.insert(0, ("user", EARLIER_CUT))
    out: list[dict] = []
    for role, t in turns:
        if out and out[-1]["role"] == role:
            out[-1]["content"] += "\n\n" + t
        else:
            out.append({"role": role, "content": t})
    return out


async def _lead_limits(db: Db, settings: Any, thread: AssistantThread) -> jobs.Limits | None:
    """A team lead's chat job gets $3 per task (capped by `employee_run_usd_max`); None keeps
    the runtime's default for everyone else."""
    from zerolag.teams.limits import is_lead, lead_usd

    if thread.agent_id is None or not await is_lead(db, thread.agent_id):
        return None
    return jobs.Limits(max_usd=lead_usd(Decimal(str(settings.assistant_job_usd)), settings))


async def _start(
    request: Request,
    db: Db,
    owner: User,
    thread: AssistantThread,
    text: str,
    undo: list,
    one_per_thread: bool = False,
) -> str:
    """Post the person's message, commit, start the job. If the runtime refuses, the new
    rows in `undo` are removed again and the refusal's sentence is shown.

    The job runs as the thread's owner: on a helper thread that is the AI employee's owner
    (their apps, their limits), with the collaborator as its actor (`start_job`)."""
    settings = request.app.state.settings
    context = await _context(db, settings, thread.id)
    message_id = await jobs.post_message(
        db, settings, thread.id, "text", {"text": text}, role="user"
    )
    await db.commit()
    try:
        return await jobs.start_job(
            request.app,
            owner_id=thread.owner_id,
            thread_id=thread.id,
            kind=EMPLOYEE_JOB_KIND if thread.agent_id else JOB_KIND,
            messages=_first_message(context, text),
            one_per_thread=one_per_thread,
            agent_id=thread.agent_id,
            limits=await _lead_limits(db, settings, thread),
        )
    except jobs.JobRefused as exc:
        await db.execute(delete(AssistantMessage).where(AssistantMessage.id == message_id))
        for row in undo:
            await db.execute(delete(type(row)).where(type(row).id == row.id))
        await db.commit()
        status = {
            jobs.TOO_MANY_JOBS: 429,
            jobs.TOO_MANY_WAITING: 429,
            jobs.THREAD_BUSY: 409,
            jobs.EMPLOYEE_PAUSED: 409,
            jobs.NO_EMPLOYEE: 404,
            jobs.HELPER_BUSY: 429,
            jobs.HELPER_WAITING_FULL: 429,
            jobs.NOT_SHARED: 404,
            jobs.SHARED_AWAY: 409,
        }.get(str(exc), 503)
        raise HTTPException(status_code=status, detail=str(exc)) from exc


def for_viewer(user: User, thread: AssistantThread, value: Any) -> Any:
    """`value` (messages, a job) as the signed-in person sees it: a collaborator viewing a
    helper thread never sees the owner's spending refusal (its amount and contact), only
    `OWNER_LIMIT_MESSAGE`; their own helper-allowance sentence stays."""
    from zerolag.proxy.limits import json_for_collaborator

    return value if thread.owner_id == user.id else json_for_collaborator(value)


@router.get("/identity")
async def identity(db: Db, owner: Owner) -> dict[str, str | None]:
    """The owner's Assistant agent id, so Studio can list and revoke its standing
    permissions with the agents' permissions API. None until the Assistant first runs."""
    return {"agent_id": await assistant_project_id(db, owner.id)}


def asked(job_id: Any) -> Any:
    """The job ended with a question (it waits for the person's answer), not a result."""
    return exists().where(AssistantMessage.job_id == job_id, AssistantMessage.kind == "question")


def _state(status: str | None, asked_question: bool) -> str:
    """A task's state from its latest job: `asking` when it ended `done` with a question."""
    if status is None:
        return "idle"
    if status == "running":
        return "working"
    if status == "done":
        return "asking" if asked_question else "done"
    return status  # waiting (an OK pending), stopped, error


def _like(q: str) -> str:
    """`q` as a literal substring pattern: `%`, `_` and the escape character match themselves."""
    return "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


@router.get("/threads")
async def list_threads(
    db: Db,
    owner: Owner,
    page: Annotated[int, Query(ge=1)] = 1,
    per: Annotated[int, Query(ge=1, le=100)] = 25,
    q: Annotated[str, Query(max_length=200)] = "",
) -> dict[str, Any]:
    """The Assistant's own threads (AI employees' show in their workspace), newest first, a
    page at a time, archived ones included; `q` matches titles, case-insensitively. Delegate
    tasks a personal token started are listed too (read-only), with `source` "From outside ·
    <token name>"; `source` is None for the owner's own threads."""
    where = [AssistantThread.owner_id == owner.id, AssistantThread.agent_id.is_(None)]
    q = q.strip()
    if q:
        where.append(AssistantThread.title.ilike(_like(q), escape="\\"))
    total = await db.scalar(select(func.count()).select_from(AssistantThread).where(*where))
    rows = (
        await db.scalars(
            select(AssistantThread)
            .where(*where)
            .order_by(AssistantThread.updated_at.desc(), AssistantThread.id.desc())
            .offset((page - 1) * per)
            .limit(per)
        )
    ).all()
    latest: dict[str, tuple[str, bool]] = {}
    if rows:
        # Each thread's latest job, and whether it ended asking a question. An active job is
        # always a thread's latest (one at a time per thread).
        found = await db.execute(
            select(AssistantJob.thread_id, AssistantJob.status, asked(AssistantJob.id))
            .where(AssistantJob.thread_id.in_([t.id for t in rows]))
            .ext(distinct_on(AssistantJob.thread_id))
            .order_by(
                AssistantJob.thread_id, AssistantJob.created_at.desc(), AssistantJob.id.desc()
            )
        )
        latest = {tid: (status, bool(flag)) for tid, status, flag in found.all()}
    sources = await _sources(db, [t.id for t in rows if t.outside])
    threads = []
    for t in rows:
        status, asked_question = latest.get(t.id, (None, False))
        threads.append(
            {
                "id": t.id,
                "title": t.title,
                "created_at": _iso(t.created_at),
                "updated_at": _iso(t.updated_at),
                "active": status in ACTIVE,
                "state": _state(status, asked_question),
                "private": t.private,
                "read_outside_data": t.read_outside_data,
                "outside": t.outside,
                "source": (sources.get(t.id) or FROM_OUTSIDE.removesuffix(" · "))
                if t.outside
                else None,
            }
        )
    return {"threads": threads, "total": total or 0, "page": page, "per": per}


@router.post("/threads", status_code=201)
async def create_thread(request: Request, db: Db, owner: Owner, body: MessageBody) -> dict:
    thread = AssistantThread(owner_id=owner.id, title=_title_of(body.message), private=body.private)
    db.add(thread)
    await db.flush()
    job_id = await _start(request, db, owner, thread, body.message, undo=[thread])
    return {"thread_id": thread.id, "job_id": job_id}


async def _sources(db: Db, outside_ids: list[str]) -> dict[str, str]:
    """ "From outside · <token name>" by thread id, for the outside threads among `outside_ids`."""
    if not outside_ids:
        return {}
    named = await db.execute(
        select(EmployeeTask.thread_id, PersonalToken.name)
        .join(PersonalToken, PersonalToken.id == EmployeeTask.token_id)
        .where(EmployeeTask.thread_id.in_(outside_ids))
    )
    return {tid: FROM_OUTSIDE + name for tid, name in named.all()}


@router.get("/threads/{thread_id}")
async def get_thread(thread_id: str, request: Request, db: Db, owner: Owner) -> dict[str, Any]:
    thread = await _thread(db, owner, thread_id)
    settings = request.app.state.settings
    rows = (
        await db.scalars(
            select(AssistantMessage)
            .where(AssistantMessage.thread_id == thread.id)
            .order_by(AssistantMessage.created_at, AssistantMessage.id)
        )
    ).all()
    # A task's spend and time are its jobs' (a reply starts another job in the same thread).
    spent, seconds, count = (
        await db.execute(
            select(
                func.coalesce(func.sum(AssistantJob.spent_usd), 0),
                func.coalesce(func.sum(AssistantJob.active_seconds), 0.0),
                func.count(AssistantJob.id),
            ).where(AssistantJob.thread_id == thread.id)
        )
    ).one()
    return {
        "id": thread.id,
        "title": thread.title,
        "spent_usd": _usd(spent),
        "seconds": float(seconds),
        "jobs": count,
        "private": thread.private,
        "read_outside_data": thread.read_outside_data,
        "outside": thread.outside,
        "source": (
            (await _sources(db, [thread.id])).get(thread.id) or FROM_OUTSIDE.removesuffix(" · ")
            if thread.outside
            else None
        ),
        "messages": for_viewer(owner, thread, [_msg(r, settings) for r in rows]),
        "job": for_viewer(owner, thread, _job(await _latest_job(db, thread.id))),
    }


@router.post("/threads/{thread_id}/messages")
async def send_message(
    thread_id: str, request: Request, db: Db, owner: Owner, body: MessageBody
) -> dict[str, str]:
    # The thread row is locked for the check and the new message; the runtime then checks
    # again under its per-owner lock as it creates the job, so two sends can't both start one.
    thread = await _thread(db, owner, thread_id, lock=True)
    if thread.archived_at is not None:
        # An employee chat that was replaced by a new conversation (e.g. in another tab).
        raise HTTPException(status_code=409, detail=MSG_ARCHIVED)
    if thread.routine_id is not None:
        # A routine's thread is read-only: only its runs post there, so a message can't
        # start a job that re-handles the routine's mail.
        raise HTTPException(status_code=409, detail=MSG_ROUTINE_THREAD)
    if thread.outside:
        # An outside task's thread is read-only too: its job answers the outside caller.
        raise HTTPException(status_code=409, detail=MSG_OUTSIDE_THREAD)
    if thread.handoff:
        # A hand-off's thread is read-only too: its job answers the agent that asked.
        raise HTTPException(status_code=409, detail=MSG_HANDOFF_THREAD)
    if thread.helper_user_id is not None and thread.helper_user_id != owner.id:
        # A collaborator's test conversation: the owner reads it, only the collaborator asks.
        raise HTTPException(status_code=409, detail=MSG_HELPER_THREAD)
    if thread.helper_user_id is not None and await _paused(db, thread):
        # Pausing an AI employee stops its collaborators' tests too (not the owner's chat).
        raise HTTPException(status_code=409, detail=MSG_EMPLOYEE_PAUSED)
    latest = await _latest_job(db, thread.id)
    if latest is not None and latest.status in ACTIVE:
        raise HTTPException(status_code=409, detail=MSG_BUSY)
    job_id = await _start(request, db, owner, thread, body.message, undo=[], one_per_thread=True)
    return {"job_id": job_id}


@router.get("/threads/{thread_id}/events")
async def events(
    thread_id: str,
    request: Request,
    db: Db,
    owner: Owner,
    after: Annotated[str | None, Query(max_length=100)] = None,
) -> dict[str, Any]:
    thread = await _thread(db, owner, thread_id)
    stmt = select(AssistantMessage).where(AssistantMessage.thread_id == thread.id)
    if after:
        mark = await db.scalar(
            select(AssistantMessage).where(
                AssistantMessage.id == after, AssistantMessage.thread_id == thread.id
            )
        )
        if mark is not None:
            stmt = stmt.where(
                or_(
                    AssistantMessage.created_at > mark.created_at,
                    and_(
                        AssistantMessage.created_at == mark.created_at,
                        AssistantMessage.id > mark.id,
                    ),
                )
            )
    rows = (await db.scalars(stmt.order_by(AssistantMessage.created_at, AssistantMessage.id))).all()
    settings = request.app.state.settings
    return {
        "messages": for_viewer(owner, thread, [_msg(r, settings) for r in rows]),
        "job": for_viewer(owner, thread, _job(await _latest_job(db, thread.id))),
    }


# Zerolag's own bookkeeping tools: the chat already shows them as the plan, its progress and
# the result (or its question), so the step list leaves them out.
BOOKKEEPING = ("share_plan", "progress", "ask_person", "final_answer")


@router.get("/jobs/{job_id}/steps")
async def job_steps(job_id: str, request: Request, db: Db, owner: Owner) -> dict[str, Any]:
    """The job's tool steps in words, oldest first. Each summary is built from the step's
    input only, never its result."""
    job = await _job_thread(db, owner, job_id)
    thread = await _thread(db, owner, job.thread_id)
    rows = (
        await db.scalars(
            select(AssistantStep)
            .where(
                AssistantStep.job_id == job_id,
                AssistantStep.kind == "tool",
                AssistantStep.name.not_in(BOOKKEEPING),
            )
            .order_by(AssistantStep.seq)
        )
    ).all()
    settings = request.app.state.settings
    out = []
    for r in rows:
        body = jobs.unseal(r.body_json, settings) or {}
        data = body.get("input") if isinstance(body, dict) else None
        out.append(
            {
                "seq": r.seq,
                "tool": r.name,
                "summary": step_words.summary(
                    r.name, data, body.get("result") if isinstance(body, dict) else None
                ),
                "status": r.status,
                "at": _iso(r.created_at),
            }
        )
    return {"steps": for_viewer(owner, thread, out)}


@router.post("/jobs/{job_id}/stop", status_code=204)
async def stop_job(job_id: str, db: Db, owner: Owner) -> Response:
    # A person can always stop their own job, even on an AI employee they no longer reach;
    # anyone else's only on a thread they may see (a collaborator's helper thread).
    job = await db.scalar(select(AssistantJob).where(AssistantJob.id == job_id))
    if job is None or job.owner_id != owner.id:
        job = await _job_thread(db, owner, job_id)
    await jobs.request_stop(db, job.owner_id, job_id)
    return Response(status_code=204)


@router.post("/messages/{message_id}/create-employee")
async def create_employee(
    message_id: str, request: Request, db: Db, owner: Owner
) -> dict[str, str]:
    from zerolag.scoped import OwnerScope

    # A proposal on a thread of theirs with someone else's AI employee: only while they still
    # reach it (`still_reaches`).
    thread = await db.scalar(
        select(AssistantThread)
        .join(AssistantMessage, AssistantMessage.thread_id == AssistantThread.id)
        .where(AssistantMessage.id == message_id, AssistantThread.owner_id == owner.id)
    )
    if thread is not None:
        await still_reaches(db, owner, thread)
    project_id = await handoff.create_employee(request, OwnerScope(db, owner.id), message_id)
    return {"project_id": project_id}
