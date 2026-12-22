"""When a queued task starts: decided in SQL, not by DBOS queues (Zerolag runs none, and DBOS
3.7 has one partition limit per queue while agents' `concurrency` varies).

A task counts as running from the moment its workflow id is stored (`durable.start`) until it
reaches a final status, waits for approvals included. A queued task (no workflow id) starts,
oldest first, when its agent (scope) runs fewer than its `concurrency`, its owner fewer than
`agent_tasks_per_owner_max` and Zerolag fewer than `agent_tasks_max`; otherwise it waits (it
is never refused here). `run_admission` admits every 2 s while DBOS runs; a request that
creates a task admits at once. Batch items have their own ceiling (`durable.run_children`).
"""

import asyncio
import logging
from collections import Counter
from typing import Any

from sqlalchemy import func, select

from zerolag.agents.models import NativeTask
from zerolag.agents.task import durable, messages
from zerolag.agents.task.store import TERMINAL
from zerolag.assistant import runtime as jobs
from zerolag.builder.models import Project

log = logging.getLogger(__name__)

INTERVAL_S = 2.0
SCAN_MAX = 1000  # queued tasks looked at per pass, oldest first


def _lock(app: Any) -> asyncio.Lock:
    return app.state.__dict__.setdefault("agent_admission_lock", asyncio.Lock())


async def admit(app: Any) -> int:
    """Start the queued tasks the ceilings allow now; returns how many started. Nothing while
    DBOS isn't running in this process."""
    if not jobs.running(app):
        return 0
    async with _lock(app):
        return await _admit(app)


async def _admit(app: Any) -> int:
    settings = app.state.settings
    per_owner_max = settings.agent_tasks_per_owner_max
    total_max = settings.agent_tasks_max
    active = (NativeTask.status.notin_(TERMINAL), NativeTask.workflow_id.is_not(None))
    scope_cols = (NativeTask.project_id, NativeTask.env, NativeTask.session)
    async with app.state.sessionmaker() as db:
        by_scope = {
            (p, e, s): n
            for p, e, s, n in (
                await db.execute(
                    select(*scope_cols, func.count()).where(*active).group_by(*scope_cols)
                )
            ).all()
        }
        by_owner = Counter(
            {
                owner: n
                for owner, n in (
                    await db.execute(
                        select(Project.owner_id, func.count())
                        .select_from(NativeTask)
                        .join(Project, Project.id == NativeTask.project_id)
                        .where(*active)
                        .group_by(Project.owner_id)
                    )
                ).all()
            }
        )
        queued = (
            await db.execute(
                select(NativeTask, Project.owner_id)
                .join(Project, Project.id == NativeTask.project_id)
                .where(NativeTask.status.notin_(TERMINAL), NativeTask.workflow_id.is_(None))
                .order_by(NativeTask.seq)
                .limit(SCAN_MAX)
            )
        ).all()
    total = sum(by_scope.values())
    scopes = Counter(by_scope)
    started = 0
    for task, owner in queued:
        if total >= total_max:
            break
        key = (task.project_id, task.env, task.session)
        if by_owner[owner] >= per_owner_max or scopes[key] >= durable.concurrency(task):
            continue
        if await _start(app, task):  # one that can't start has ended: it holds no slot
            started += 1
            total += 1
            by_owner[owner] += 1
            scopes[key] += 1
    return started


async def _start(app: Any, task: NativeTask) -> bool:
    """Start one admitted task; a task that can't start ends `failed` with a plain
    sentence (it would otherwise wait for good)."""
    from zerolag.agents.router import UNREADABLE_MESSAGE, Unreadable

    try:
        ctx = await durable.task_ctx(app, task.id)
        await durable.start(app, ctx, task.id, durable.SHAPE_WORKFLOWS[task.shape])
        return True
    except Unreadable:
        error = UNREADABLE_MESSAGE
    except Exception:
        log.exception("could not start a task")
        error = messages.UNEXPECTED
    try:
        await durable.end_outside(app, task, "failed", error)
    except Exception:
        log.exception("could not end a task that couldn't start")
    return False


async def run_admission(app: Any, *, interval_s: float = INTERVAL_S) -> None:
    """Admit every `interval_s` seconds while DBOS runs in this process (a stop ends it)."""
    while jobs.running(app):
        try:
            await admit(app)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("task admission failed")
        await asyncio.sleep(interval_s)
