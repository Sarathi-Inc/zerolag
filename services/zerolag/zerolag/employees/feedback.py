"""Reading one finished AI employee job (a chat answer or a routine run) for a rating.

The owner's own job (`read_job`): what it was asked, the chat before it, its answer, and its
app results recorded for replay. Someone else's job on a shared AI employee (`failing_step`):
only which step went wrong, never what it was asked, answered or read."""

import re
from typing import Any

from sqlalchemy import select

from zerolag.assistant.models import (
    AssistantJob,
    AssistantMessage,
    AssistantStep,
    AssistantThread,
    on_helper_thread,
)
from zerolag.assistant.runtime import unseal
from zerolag.connections.tools import APP_RUN
from zerolag.employees.cases import BOOKKEEPING, MAX_INPUT_CHARS, MAX_ROUTINE_CHARS, record_steps
from zerolag.employees.models import EmployeeRoutine

FINISHED_ONLY = "Rate a finished answer."
# A step's error as a shared AI employee's owner reads it: never the app's own text, which can
# carry the person's data.
STEP_FAILED = "This step didn't work."
STEP_UNFINISHED = "This step never finished."
# An app or action name as a step names it (never its arguments or results).
_NAME = re.compile(r"[A-Za-z0-9_.-]{1,64}")
HISTORY_MAX = 10
ROUTINE_FALLBACK = "Routine"  # a routine dropped from the plan since the run


class NotFinished(Exception):
    """The job isn't done yet; str(e) is FINISHED_ONLY."""


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        return "\n".join(
            str(b.get("text") or "").strip()
            for b in content
            if isinstance(b, dict) and b.get("type") == "text" and b.get("text")
        ).strip()
    return ""


def conversation(turns: list[dict]) -> list[dict]:
    """The chat before the input as a case's history: text turns, consecutive turns of one role
    joined, the newest HISTORY_MAX kept, starting with a user turn and ending with the
    employee's reply (leading assistant turns and a trailing user turn are dropped), so
    history + input is a valid conversation."""
    out: list[dict] = []
    for m in turns:
        role, text = m.get("role"), _text(m.get("content"))
        if role not in ("user", "assistant") or not text:
            continue
        if out and out[-1]["role"] == role:
            out[-1]["content"] += "\n\n" + text
        else:
            out.append({"role": role, "content": text})
    if out and out[-1]["role"] == "user":
        out.pop()
    out = out[-HISTORY_MAX:]
    while out and out[0]["role"] != "user":
        out.pop(0)
    return out


async def _finished_job(
    db: Any, project_id: str, person_id: str, job_id: str, helper_ok: bool = True
) -> Any:
    """The person's job on this employee, or None (a helper thread's too unless `helper_ok`);
    NotFinished unless it is done."""
    job = await db.scalar(
        select(AssistantJob).where(
            AssistantJob.id == job_id,
            AssistantJob.agent_id == project_id,
            AssistantJob.owner_id == person_id,
            *(() if helper_ok else (~on_helper_thread(),)),
        )
    )
    if job is not None and job.status != "done":
        raise NotFinished(FINISHED_ONLY)
    return job


async def read_job(app: Any, project_id: str, person_id: str, job_id: str) -> dict | None:
    """The job's rating content, or None when it isn't `person_id`'s job on this employee
    (callers pass the employee's owner: only their own job is read whole). Raises
    NotFinished(FINISHED_ONLY) unless the job is done; ConnectionsError (a plain sentence) when
    its sealed rows can't be opened, ValueError when they don't hold JSON.

    `input` is the job's request: the last user turn of the messages it started with (its
    earlier turns are the chat it was given, kept as `history`). `output` is the answer it
    posted; `recorded` its done tool calls, bookkeeping dropped (`record_steps`)."""
    settings = app.state.settings
    async with app.state.sessionmaker() as db:
        job = await _finished_job(db, project_id, person_id, job_id)
        if job is None:
            return None
        routine: str | None = None
        routine_id = await db.scalar(
            select(AssistantThread.routine_id).where(AssistantThread.id == job.thread_id)
        )
        if routine_id is not None:
            name = await db.scalar(
                select(EmployeeRoutine.name).where(EmployeeRoutine.id == routine_id)
            )
            routine = (name or ROUTINE_FALLBACK)[:MAX_ROUTINE_CHARS]
        first = unseal(job.input_json, settings) or []
        first = [m for m in first if isinstance(m, dict)]
        last_user = max((i for i, m in enumerate(first) if m.get("role") == "user"), default=None)
        request = _text(first[last_user].get("content")) if last_user is not None else ""
        before = first[:last_user] if last_user is not None else []
        answer = await db.scalar(
            select(AssistantMessage)
            .where(AssistantMessage.job_id == job.id, AssistantMessage.kind == "result")
            .order_by(AssistantMessage.created_at.desc(), AssistantMessage.id.desc())
            .limit(1)
        )
        output = str((unseal(answer.body_json, settings) or {}).get("text") or "") if answer else ""
        rows = await db.scalars(
            select(AssistantStep)
            .where(
                AssistantStep.job_id == job.id,
                AssistantStep.kind == "tool",
                AssistantStep.status == "done",
            )
            .order_by(AssistantStep.seq)
        )
        steps = []
        for row in rows:
            body = unseal(row.body_json, settings) or {}
            data = body.get("input") if isinstance(body.get("input"), dict) else {}
            result = body.get("result")
            steps.append(
                (row.name, data, result if isinstance(result, dict) else {"result": result})
            )
    return {
        "input": request[:MAX_INPUT_CHARS],
        "history": conversation(before),
        "output": output,
        "routine": routine,
        "recorded": record_steps(steps),
    }


def _failed(status: str, body: dict) -> bool:
    result = body.get("result")
    return status == "unknown" or (
        isinstance(result, dict) and (result.get("ok") is False or bool(result.get("error")))
    )


def _named(data: Any, key: str) -> str | None:
    value = data.get(key) if isinstance(data, dict) else None
    return value if isinstance(value, str) and _NAME.fullmatch(value) else None


async def failing_step(app: Any, project_id: str, person_id: str, job_id: str) -> dict | None:
    """What may be kept of `person_id`'s own finished job on someone else's shared AI employee:
    `{"step": {tool, app, action, status, error} | None}`, the first tool step that failed,
    else the last one (bookkeeping left out). `app` and `action` are the names an app call
    gave (None otherwise), never its arguments; `error` is one of Zerolag's sentences, never
    the app's. Helper-thread jobs are left out.
    None when it isn't the person's job on this employee; raises like `read_job`. Results are
    opened only to tell whether a step failed, and nothing of them is returned."""
    settings = app.state.settings
    async with app.state.sessionmaker() as db:
        job = await _finished_job(db, project_id, person_id, job_id, helper_ok=False)
        if job is None:
            return None
        rows = await db.scalars(
            select(AssistantStep)
            .where(AssistantStep.job_id == job.id, AssistantStep.kind == "tool")
            .order_by(AssistantStep.seq)
        )
        last: dict | None = None
        for row in rows:
            if row.name in BOOKKEEPING or not 1 <= len(row.name) <= 64:
                continue
            body = unseal(row.body_json, settings) if row.body_json else None
            body = body if isinstance(body, dict) else {}
            app_call = row.name == APP_RUN  # another tool's `app`/`action` are its own data
            names = {
                "tool": row.name,
                "app": _named(body.get("input"), "app") if app_call else None,
                "action": _named(body.get("input"), "action") if app_call else None,
            }
            if _failed(row.status, body):
                error = STEP_UNFINISHED if row.status == "unknown" else STEP_FAILED
                return {"step": {**names, "status": "failed", "error": error}}
            last = {**names, "status": row.status, "error": None}
    return {"step": last}
