"""A hand-off to a deployed chat or io agent: one `POST /v1/runs` to its live container.

The key is read back from the container's environment and checked against the stored hash
(`activity.deployed_source`, as Activity does), so no agent needs a redeploy. The caller gets
the answer at once (no wait); the agent's run is its own (a chat agent gets no
conversation). A send-back is a new run with the earlier answer and the fix appended.

What the agent sends is not trusted: an answer that isn't text, or that holds one of the
container's secrets, is refused, and every failure is a plain sentence (never a key, URL or
container name).

Cost is best-effort: the agent's metered model spend between the call's start and end
(its end users' calls at the same moment may be included). It is kept on the hand-off (also
when the call was stopped), where the task's one budget counts it, and not charged to the
caller's own job.

There is no per-call spend cap: a deployed agent's run is its own (bounded only by its own
limits and the owner's daily cap), so a call is only refused up front when the task has less
than `chain.MIN_START_USD` left for hand-offs; what it spent counts once it returns.
"""

import json
import logging
import re
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import httpx
from sqlalchemy import func, select

from zerolag.assistant import runtime as jobs
from zerolag.builder.models import Project
from zerolag.handoffs import chain, members
from zerolag.handoffs.models import Handoff
from zerolag.handoffs.to_employee import STOPPED, caller_seq
from zerolag.proxy.metering import UsageEvent
from zerolag.runtime import activity, agents
from zerolag.runtime.models import AgentRuntime

log = logging.getLogger(__name__)

NO_ANSWER = "it didn't answer"
UNREADABLE = "its answer couldn't be read"
RUN_FAILED = "its run failed"
ANSWER_MAX = 64 * 1024  # characters of an answer passed on
# The agent's run id, kept for a send-back's feedback: as a rating's run id (`feedback.routes`).
RUN_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")


def _now() -> datetime:
    return datetime.now(UTC)


def run_input(request: str, earlier: str | None, what_to_fix: str | None) -> str:
    """The run's input: the request, and for a send-back the earlier answer and the fix as
    plain labelled sections."""
    if earlier is None or what_to_fix is None:
        return request
    return f"{request}\n\nYour earlier answer:\n{earlier}\n\nWhat to fix:\n{what_to_fix}"


def _answer(
    response: httpx.Response, secrets: list[str]
) -> tuple[str | None, str | None, str | None]:
    """(answer, None, the agent's run id) or (None, the reason it failed, None)."""
    if response.status_code != 200:
        return None, NO_ANSWER, None
    raw = response.text
    if any(s and s in raw for s in secrets):
        return None, UNREADABLE, None
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):
        return None, UNREADABLE, None
    if not isinstance(body, dict):
        return None, UNREADABLE, None
    if body.get("status") != "succeeded":
        return None, RUN_FAILED, None
    output = body.get("output")
    if not isinstance(output, str):
        return None, UNREADABLE, None
    run_id = body.get("run_id")
    run_id = run_id if isinstance(run_id, str) and RUN_ID.fullmatch(run_id) else None
    return output[:ANSWER_MAX], None, run_id


async def _spent(app: Any, owner_id: str, project_id: str, start: datetime, end: datetime):
    """The agent's metered spend between `start` and `end` (best-effort)."""
    async with app.state.sessionmaker() as db:
        runtime_id = await db.scalar(
            select(AgentRuntime.id).where(AgentRuntime.project_id == project_id)
        )
        if runtime_id is None:
            return Decimal(0)
        total = await db.scalar(
            select(func.coalesce(func.sum(UsageEvent.cost_usd), 0)).where(
                UsageEvent.owner_id == owner_id,
                UsageEvent.agent_id == runtime_id,
                UsageEvent.created_at >= start,
                UsageEvent.created_at <= end,
            )
        )
    return Decimal(total or 0)


async def call(
    ctx: jobs.JobContext,
    pos: chain.Position,
    member: members.Member,
    request: str,
    *,
    send_back_of: Handoff | None,
    what_to_fix: str | None,
) -> jobs.ToolOutcome:
    """Record the hand-off, ask the deployed agent once, and return its answer. Only the
    person's own deployed agents: one runs on its owner's account and cost, so a shared lead's
    run never calls its owner's (`members.in_run` doesn't offer them)."""
    app, settings = ctx.app, ctx.settings
    async with app.state.sessionmaker() as db:
        owner_id = await db.scalar(select(Project.owner_id).where(Project.id == member.project_id))
    if owner_id != ctx.owner_id:
        return jobs.ToolOutcome({"ok": False, "error": chain.NOT_READY.format(name=member.name)})
    given: dict[str, str] = {"request": request}
    earlier: str | None = None
    if send_back_of is not None and what_to_fix is not None:
        given["what_to_fix"] = what_to_fix
        earlier = str((jobs.unseal(send_back_of.result_json, settings) or {}).get("text") or "")
    async with app.state.sessionmaker() as db:
        row = Handoff(
            owner_id=ctx.owner_id,
            root_job_id=pos.root_job_id,
            caller_job_id=ctx.job_id,
            caller_seq=await caller_seq(db, ctx.job_id),
            caller_agent_id=ctx.agent_id,
            callee_project_id=member.project_id,
            callee_kind="agent",
            depth=pos.depth + 1,
            chain=[*pos.chain, member.project_id],
            send_back_of=send_back_of.id if send_back_of is not None else None,
            status="running",
            input_json=jobs.seal(given, settings),
            outside=pos.outside,
            started_at=_now(),
        )
        db.add(row)
        await db.commit()
        handoff_id = row.id

    answer: str | None = None
    run_id: str | None = None
    error: str | None = None
    cost = Decimal(0)
    start = _now()
    try:
        src = await activity.deployed_source(app, member.project_id)
    except Exception as exc:  # noqa: BLE001 - never the text; the row must still end
        log.warning("a hand-off couldn't find its agent: %s", type(exc).__name__)
        src, error = None, chain.MEMBER_FAILED.format(name=member.name, reason=NO_ANSWER)
    if src is None:
        error = error or chain.NOT_READY.format(name=member.name)
    else:
        try:
            response = await agents.call_agent(
                app,
                src.container,
                src.key,
                "POST",
                "/v1/runs",
                {"input": run_input(request, earlier, what_to_fix)},
            )
            answer, reason, run_id = _answer(response, src.secrets)
        except Exception as exc:  # noqa: BLE001 - never the text: it can hold the URL
            log.warning("a hand-off to an agent got no answer: %s", type(exc).__name__)
            reason = NO_ANSWER
        if reason is not None:
            error = chain.MEMBER_FAILED.format(name=member.name, reason=reason)
        try:
            cost = await _spent(app, ctx.owner_id, member.project_id, start, _now())
        except Exception as exc:  # noqa: BLE001 - cost is best-effort
            log.warning("a hand-off's cost couldn't be read: %s", type(exc).__name__)

    stored: dict[str, Any] = {"text": answer} if error is None else {"error": error}
    if error is None and run_id is not None:
        stored["run_id"] = run_id  # the agent's own run: a send-back's feedback is on it
    async with app.state.sessionmaker() as db:
        row = await db.scalar(select(Handoff).where(Handoff.id == handoff_id).with_for_update())
        if row is not None:
            row.cost_usd = cost  # always: the task's one budget counts what the call spent
            if row.status == "running":
                row.status = "done" if error is None else "failed"
                row.result_json = jobs.seal(stored, settings)
                row.ended_at = _now()
            else:
                # A stop (the caller's task, or the sweep) won: the caller hears that, not
                # the late answer.
                kept = (jobs.unseal(row.result_json, settings) or {}).get("error")
                error = (
                    kept
                    if isinstance(kept, str)
                    else chain.MEMBER_FAILED.format(name=member.name, reason=STOPPED)
                )
        await db.commit()
    if error is not None:
        return jobs.ToolOutcome({"ok": False, "handoff_id": handoff_id, "error": error})
    # The cost stays on the hand-off (the budget and the trace read it there): it is not
    # charged to the caller's own job as well.
    return jobs.ToolOutcome(
        {"ok": True, "handoff_id": handoff_id, "from": member.name, "answer": answer}
    )
