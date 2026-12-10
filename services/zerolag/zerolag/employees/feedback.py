"""Reading one finished AI employee job (a chat answer or a routine run) for the owner's rating:
what it was asked, the chat before it, its answer, and its app results recorded for replay."""

from typing import Any

from sqlalchemy import select

from zerolag.assistant.models import AssistantJob, AssistantMessage, AssistantStep, AssistantThread
from zerolag.assistant.runtime import unseal
from zerolag.employees.cases import MAX_INPUT_CHARS, MAX_ROUTINE_CHARS, record_steps
from zerolag.employees.models import EmployeeRoutine

FINISHED_ONLY = "Rate a finished answer."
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


async def read_job(app: Any, project_id: str, owner_id: str, job_id: str) -> dict | None:
    """The job's rating content, or None when it isn't this owner's employee's job. Raises
    NotFinished(FINISHED_ONLY) unless the job is done; ConnectionsError (a plain sentence) when
    its sealed rows can't be opened, ValueError when they don't hold JSON.

    `input` is the job's request: the last user turn of the messages it started with (its
    earlier turns are the chat it was given, kept as `history`). `output` is the answer it
    posted; `recorded` its done tool calls, bookkeeping dropped (`record_steps`)."""
    settings = app.state.settings
    async with app.state.sessionmaker() as db:
        job = await db.scalar(
            select(AssistantJob).where(
                AssistantJob.id == job_id,
                AssistantJob.agent_id == project_id,
                AssistantJob.owner_id == owner_id,
            )
        )
        if job is None:
            return None
        if job.status != "done":
            raise NotFinished(FINISHED_ONLY)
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
