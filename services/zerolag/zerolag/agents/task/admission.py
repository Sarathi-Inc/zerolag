"""When a queued task starts: decided in SQL, not by DBOS queues (Zerolag runs none, and DBOS
3.7 has one partition limit per queue while agents' `concurrency` varies).

A task counts as running from the moment its workflow id is stored (`durable.start`) until it
reaches a final status, waits for approvals included. A queued task (no workflow id) starts,
oldest first, when its agent (scope) runs fewer than its `concurrency`, its owner fewer than
`agent_tasks_per_owner_max` and Zerolag fewer than `agent_tasks_max`; otherwise it waits (it
is never refused here). "Owner" is whoever pays (`_payer`): the project's owner for a deployed
agent or a build check, the session's person for a Try session (Level 10: a co-editor's
session spends on their own account). Candidates are chosen fairly in SQL (`_candidates`): an agent or
owner at its limit contributes none, so one backlog never hides another owner's task. A build
check's tasks (`check` scopes) are the owner's metered test work, exempt from the owner's and
Zerolag's task ceilings as check runs are from the run ceilings: they neither wait for nor take
those slots (`_check_candidates`), but their agent's own `concurrency` still holds. A
deployed agent that doesn't serve (undeployed, failed) starts none of its queued tasks
(`_serving`).
`run_admission` admits every 2 s while DBOS runs, first re-queueing a task whose stored
workflow DBOS never started (`durable.requeue_lost_starts`); a request that creates a task
admits at once (shielded: a request cut off never cuts a start in two). Batch items have their own ceiling (`durable.run_children`).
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
from zerolag.proxy.tokens import ModelToken

log = logging.getLogger(__name__)

INTERVAL_S = 2.0
# How long a task may name a workflow DBOS doesn't know before the tick re-queues it (a
# start lost between storing the id and starting the workflow; a start takes milliseconds).
ORPHAN_GRACE_S = 10.0


def _lock(app: Any) -> asyncio.Lock:
    return app.state.__dict__.setdefault("agent_admission_lock", asyncio.Lock())


async def admit(app: Any) -> int:
    """Start the queued tasks the ceilings allow now; returns how many started. Nothing while
    DBOS isn't running in this process."""
    if not jobs.running(app):
        return 0
    async with _lock(app):
        return await _admit(app)


# A Try session's scope is named after its model token (`AgentScope(..., "preview",
# session=<token id>)`): the token's account is the session's payer.
_TOKEN_OF_SESSION = (NativeTask.env == "preview") & (ModelToken.id == NativeTask.session)


def _payer() -> Any:
    """Whose ceiling a task counts against: a Try session's payer (its token's account),
    else the project's owner. Needs `Project` joined and `ModelToken` outer-joined on
    `_TOKEN_OF_SESSION`."""
    return func.coalesce(ModelToken.owner_id, Project.owner_id)


def _scope_key(t: Any) -> tuple[Any, Any, Any]:
    return (t.project_id, t.env, t.session)


_CHECK = "check"  # a build check's scopes: outside the owner's and Zerolag's ceilings


async def _admit(app: Any) -> int:
    settings = app.state.settings
    per_owner_max = settings.agent_tasks_per_owner_max
    total_max = settings.agent_tasks_max
    active = (NativeTask.status.notin_(TERMINAL), NativeTask.workflow_id.is_not(None))
    counted = (*active, NativeTask.env != _CHECK)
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
        payer = _payer()
        by_owner = Counter(
            {
                owner: n
                for owner, n in (
                    await db.execute(
                        select(payer, func.count())
                        .select_from(NativeTask)
                        .join(Project, Project.id == NativeTask.project_id)
                        .outerjoin(ModelToken, _TOKEN_OF_SESSION)
                        .where(*counted)
                        .group_by(payer)
                    )
                ).all()
            }
        )
        total = sum(n for (_p, env, _s), n in by_scope.items() if env != _CHECK)
        free = total_max - total
        queued = (await db.execute(_candidates(per_owner_max, free))).all() if free > 0 else []
        checks = (await db.scalars(_check_candidates())).all()
    scopes = Counter(by_scope)
    started = 0
    for task in checks:  # only their agent's concurrency holds them
        key = _scope_key(task)
        if scopes[key] >= durable.concurrency(task):
            continue
        if await _start(app, task):
            started += 1
            scopes[key] += 1
    for task, owner in queued:
        if total >= total_max:
            break
        key = _scope_key(task)
        if by_owner[owner] >= per_owner_max or scopes[key] >= durable.concurrency(task):
            continue
        if await _start(app, task):  # one that can't start holds no slot
            started += 1
            total += 1
            by_owner[owner] += 1
            scopes[key] += 1
    return started


def _candidates(per_owner_max: int, free: int) -> Any:
    """The queued tasks that may start now, fairly: of each agent only as many of its oldest
    as it has free slots (its `concurrency` less what it runs), of each owner (payer:
    `_payer`) only as many of those as the owner has free slots, then the oldest `free` of
    what is left. An owner or agent at its limit contributes nothing, so a long backlog never
    hides another owner's task."""
    scope_cols = (NativeTask.project_id, NativeTask.env, NativeTask.session)
    running = (
        NativeTask.status.notin_(TERMINAL),
        NativeTask.workflow_id.is_not(None),
        NativeTask.env != _CHECK,
    )
    by_scope = (
        select(*scope_cols, func.count().label("n"))
        .where(*running)
        .group_by(*scope_cols)
        .subquery()
    )
    payer = _payer()
    by_owner = (
        select(payer.label("owner_id"), func.count().label("n"))
        .select_from(NativeTask)
        .join(Project, Project.id == NativeTask.project_id)
        .outerjoin(ModelToken, _TOKEN_OF_SESSION)
        .where(*running)
        .group_by(payer)
        .subquery()
    )
    wanted = _wanted_concurrency()
    scope_n = func.coalesce(by_scope.c.n, 0)
    owner_n = func.coalesce(by_owner.c.n, 0)
    per_scope = (
        select(
            NativeTask.seq,
            payer.label("owner_id"),
            owner_n.label("owner_n"),
            func.row_number().over(partition_by=scope_cols, order_by=NativeTask.seq).label("rn"),
            (wanted - scope_n).label("scope_free"),
        )
        .join(Project, Project.id == NativeTask.project_id)
        .outerjoin(ModelToken, _TOKEN_OF_SESSION)
        .outerjoin(
            by_scope,
            (by_scope.c.project_id == NativeTask.project_id)
            & (by_scope.c.env == NativeTask.env)
            & (by_scope.c.session == NativeTask.session),
        )
        .outerjoin(by_owner, by_owner.c.owner_id == payer)
        .where(
            NativeTask.status.notin_(TERMINAL),
            NativeTask.workflow_id.is_(None),
            NativeTask.env != _CHECK,
            owner_n < per_owner_max,
            _serving(),
        )
        .subquery()
    )
    per_owner = (
        select(
            per_scope.c.seq,
            per_scope.c.owner_id,
            func.row_number()
            .over(partition_by=per_scope.c.owner_id, order_by=per_scope.c.seq)
            .label("rn_owner"),
            per_scope.c.owner_n,
        )
        .where(per_scope.c.rn <= per_scope.c.scope_free)
        .subquery()
    )
    return (
        select(NativeTask, per_owner.c.owner_id)
        .join(per_owner, per_owner.c.seq == NativeTask.seq)
        .where(per_owner.c.rn_owner <= per_owner_max - per_owner.c.owner_n)
        .order_by(NativeTask.seq)
        .limit(free)
    )


def _serving() -> Any:
    """A deployed agent's queued tasks start only while it serves (`router.deployed_row`'s
    rule: `running`, or `deploying` over a deployment that still serves): an undeployed or
    failed agent has no model token, so its tasks would only fail. Other scopes always."""
    from sqlalchemy import and_, exists, or_

    from zerolag.runtime.models import AgentRuntime

    not_serving = exists().where(
        AgentRuntime.project_id == NativeTask.project_id,
        ~or_(
            AgentRuntime.deployed_status == "running",
            and_(
                AgentRuntime.deployed_status == "deploying",
                AgentRuntime.agent_token_sealed.is_not(None),
            ),
        ),
    )
    return or_(NativeTask.env != "deployed", ~not_serving)


def _wanted_concurrency() -> Any:
    """A task's agent `concurrency` (1-10) in SQL, as `durable.concurrency` reads it."""
    return func.least(
        func.greatest(
            func.coalesce(
                NativeTask.plan_snapshot["concurrency"].as_integer(), durable.DEFAULT_CONCURRENCY
            ),
            1,
        ),
        10,
    )


def _check_candidates() -> Any:
    """The queued tasks of build checks that may start now: of each check scope only as many
    of its oldest as it has free slots (its `concurrency` less what it runs). No owner or
    global ceiling applies to them."""
    scope_cols = (NativeTask.project_id, NativeTask.env, NativeTask.session)
    by_scope = (
        select(*scope_cols, func.count().label("n"))
        .where(
            NativeTask.status.notin_(TERMINAL),
            NativeTask.workflow_id.is_not(None),
            NativeTask.env == _CHECK,
        )
        .group_by(*scope_cols)
        .subquery()
    )
    ranked = (
        select(
            NativeTask.seq,
            func.row_number().over(partition_by=scope_cols, order_by=NativeTask.seq).label("rn"),
            (_wanted_concurrency() - func.coalesce(by_scope.c.n, 0)).label("scope_free"),
        )
        .outerjoin(
            by_scope,
            (by_scope.c.project_id == NativeTask.project_id)
            & (by_scope.c.env == NativeTask.env)
            & (by_scope.c.session == NativeTask.session),
        )
        .where(
            NativeTask.status.notin_(TERMINAL),
            NativeTask.workflow_id.is_(None),
            NativeTask.env == _CHECK,
        )
        .subquery()
    )
    return (
        select(NativeTask)
        .join(ranked, ranked.c.seq == NativeTask.seq)
        .where(ranked.c.rn <= ranked.c.scope_free)
        .order_by(NativeTask.seq)
    )


async def _redeployed_as_another_shape(app: Any, task: NativeTask) -> bool:
    """The template's startup rule for a queued task: its agent was redeployed since as the
    other shape (research <-> batch), so the task can't run as asked. Only deployed agents
    are redeployed; a build that can't be read decides nothing here."""
    from zerolag.agents import config as agent_config
    from zerolag.runtime.models import AgentRuntime

    if task.env != "deployed":
        return False
    async with app.state.sessionmaker() as db:
        current = await db.scalar(
            select(AgentRuntime.deployed_build_id).where(AgentRuntime.project_id == task.project_id)
        )
    if not current or current == task.build_id:
        return False
    try:
        config = await agent_config.for_build(app, current)
    except Exception:  # noqa: BLE001  (an unreadable build decides nothing here)
        return False
    return config.task is not None and config.task.shape != task.shape


async def _start(app: Any, task: NativeTask) -> bool:
    """Start one admitted task; a task that can't start ends `failed` with a plain
    sentence (it would otherwise wait for good), and one whose agent was redeployed as the
    other shape since ends `interrupted` (INTERRUPTED_UPDATE), as the template's startup did."""
    from zerolag.agents.router import UNREADABLE_MESSAGE, Unreadable

    try:
        if await _redeployed_as_another_shape(app, task):
            await durable.end_outside(app, task, "interrupted", messages.INTERRUPTED_UPDATE)
            return False
        ctx = await durable.task_ctx(app, task.id)
        return bool(await durable.start(app, ctx, task.id, durable.SHAPE_WORKFLOWS[task.shape]))
    except durable.NotRunning:
        return False  # DBOS is stopping: it stays queued for the next start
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
            await durable.requeue_lost_starts(app, ORPHAN_GRACE_S)
            await admit(app)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("task admission failed")
        await asyncio.sleep(interval_s)
