"""The watcher (Level 8): one tick every five minutes, run by DBOS with the other ticks (it
doesn't run without DBOS: `ZEROLAG_RUNTIME=inprocess` or no `ZEROLAG_SECRET_KEY`).

For each agent with self-improvement on (an `agent_autonomy` row whose mode isn't `off`) and
each agent with an open watch, under a per-project lock so a slow tick never overlaps the
next on the same agent: collect its new runs, advance its watch, let it start an improvement
by itself (`autonomy.loop`), then start a pending rebuild check when its run slot is free. One agent's failure is logged and never stops the
others. Then it sends the notice emails that are due. Runs older than `KEEP_RUNS` go once a
day, and so do old candidates' files and images (`autonomy.tidy.clean_candidates`)."""

import asyncio
import logging
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import delete, select

from zerolag.accounts.models import User
from zerolag.assistant import runtime as jobs
from zerolag.autonomy import collect, notices
from zerolag.autonomy.models import AgentAutonomy, AgentRun, ReleaseWatch
from zerolag.builder.models import Project
from zerolag.versions import rebuild_check, runs
from zerolag.versions.models import AgentVersion

log = logging.getLogger(__name__)

TICK = "level8_watch"
EVERY_FIVE_MINUTES = "*/5 * * * *"
KEEP_RUNS = timedelta(days=35)

_locks: dict[str, asyncio.Lock] = {}
_pruned_on: date | None = None
_tidied_on: date | None = None


def _lock(project_id: str) -> asyncio.Lock:
    lock = _locks.get(project_id)
    if lock is None:
        lock = _locks[project_id] = asyncio.Lock()
    return lock


async def advance(app: Any, project_id: str, now: datetime) -> None:
    """Open a watch for a new release and move the open watch on."""
    from zerolag.autonomy import watch  # it reverts and redeploys, which import the runtime

    await watch.advance(app, project_id, now)


async def consider(app: Any, project_id: str, now: datetime) -> str | None:
    """Start an improvement by itself when a trigger holds (`autonomy.loop`)."""
    from zerolag.autonomy import loop  # it starts improvements, which import the runtime

    return await loop.consider(app, project_id, now)


async def _start_checks(app: Any, project_id: str) -> None:
    """A rebuild check left pending (the run slot was busy, or a restart) starts now."""
    if runs.busy(project_id):
        return
    async with app.state.sessionmaker() as db:
        pending = list(
            await db.scalars(
                select(AgentVersion.number)
                .where(
                    AgentVersion.project_id == project_id,
                    AgentVersion.check_status == "pending",
                )
                .order_by(AgentVersion.number)
            )
        )
        await db.commit()
    if pending:
        rebuild_check.start(app, project_id, pending[-1])  # one at a time: the slot is one


async def watch_project(app: Any, project_id: str, now: datetime, watched: bool = True) -> None:
    """Collect, advance and start a pending check; `watched` False (an agent with
    self-improvement off and no open watch) only starts its pending rebuild check."""
    lock = _lock(project_id)
    if lock.locked():
        log.info("the watch of %s is still going; skipped this tick", project_id)
        return
    async with lock:
        if watched:
            try:
                n = await collect.collect(app, project_id, now)
                if n:
                    log.info("watcher collected %d runs of %s", n, project_id)
            except Exception:
                log.exception("runs of %s couldn't be collected", project_id)
            try:
                await advance(app, project_id, now)
            except Exception:
                log.exception("the watch of %s couldn't advance", project_id)
            try:
                started = await consider(app, project_id, now)
                if started:
                    log.info("%s started a %s improvement by itself", project_id, started)
            except Exception:
                log.exception("the loop failed for %s", project_id)
        await _start_checks(app, project_id)


async def _prune(app: Any, now: datetime) -> None:
    global _pruned_on
    if _pruned_on == now.date():
        return
    async with app.state.sessionmaker() as db:
        await db.execute(delete(AgentRun).where(AgentRun.created_at < now - KEEP_RUNS))
        await db.commit()
    _pruned_on = now.date()


async def _tidy(app: Any, now: datetime) -> None:
    global _tidied_on
    if _tidied_on == now.date():
        return
    from zerolag.autonomy import tidy

    _tidied_on = now.date()  # a failed build is tried again tomorrow, not every tick
    n = await tidy.clean_candidates(app, now)
    if n:
        log.info("cleaned up %d old candidates", n)


async def _projects(app: Any) -> tuple[set[str], set[str]]:
    """(agents to watch, agents with only a pending rebuild check)."""
    async with app.state.sessionmaker() as db:
        active = (
            select(Project.id)
            .join(User, User.id == Project.owner_id)
            .where(User.disabled_at.is_(None))
        )  # a disabled account's agents are left alone
        on = set(
            await db.scalars(
                select(AgentAutonomy.project_id).where(
                    AgentAutonomy.mode != "off", AgentAutonomy.project_id.in_(active)
                )
            )
        )
        watched = set(
            await db.scalars(
                select(ReleaseWatch.project_id).where(
                    ReleaseWatch.stage != "closed", ReleaseWatch.project_id.in_(active)
                )
            )
        )
        pending = set(
            await db.scalars(
                select(AgentVersion.project_id).where(
                    AgentVersion.check_status == "pending", AgentVersion.project_id.in_(active)
                )
            )
        )
        await db.commit()
    return on | watched, pending - on - watched


async def run_watch(app: Any, now: datetime) -> None:
    """The tick."""
    try:
        watched, checks_only = await _projects(app)
    except Exception:
        log.exception("the watcher could not list agents")
        return
    for pid in sorted(watched | checks_only):
        try:
            await watch_project(app, pid, now, watched=pid in watched)
        except Exception:
            log.exception("the watcher failed for %s", pid)
    try:
        await notices.drain(app, now)
    except Exception:
        log.exception("notice emails couldn't be sent")
    try:
        await _prune(app, now)
    except Exception:
        log.exception("old runs couldn't be deleted")
    try:
        await _tidy(app, now)
    except Exception:
        log.exception("old candidates couldn't be cleaned up")


jobs.register_tick(TICK, EVERY_FIVE_MINUTES, run_watch)
