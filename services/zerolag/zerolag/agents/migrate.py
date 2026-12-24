"""Moving every agent still outside Zerolag in one run (plan 3a).

An agent is moved by the redeploy path plans 1–2 built and tested, with the build it is
deployed with now (never the latest one): drain (a task agent), copy, switch, retire. Three
groups are pending:

- `container`: still served by its container; redeployed with `deployed_build_id`.
- `copy_owed`: served inside Zerolag, but its container's history isn't fully copied yet;
  the copy is finished (`deploy._resume_move`).
- `volume`: undeployed, with history possibly left on its data volume; that is copied and
  the agent stays undeployed.

One run at a time in this process, one agent at a time inside it, in the background; each
agent's outcome is an `agent_moves` row. An agent whose deploy is in flight is skipped, never
queued behind it. An agent that can't move stays on its container, serving as before."""

import asyncio
import contextlib
import dataclasses
import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import HTTPException
from sqlalchemy import func, select, update

from zerolag.agents import config as agent_config
from zerolag.agents import legacy
from zerolag.agents.models import (
    AgentMove,
    AgentMoveRun,
    NativeConversation,
    NativeFeedback,
    NativeMemory,
    NativeRun,
    NativeTask,
)
from zerolag.agents.scope import is_native
from zerolag.assistant import runtime as jobs
from zerolag.builder.models import Project
from zerolag.generate.models import Build
from zerolag.runtime import deploy
from zerolag.runtime.models import AgentRuntime
from zerolag.runtime.target import RuntimeUnavailable

log = logging.getLogger(__name__)

BUSY = "Someone is deploying this agent; move it again in a minute."
CANT_RUN = "This version can't run inside Zerolag. Open the agent and deploy a newer version."
UNREADABLE = "Its history couldn't be read, so it stays where it is."
UNFINISHED = "The move didn't finish; it will be retried when Zerolag next starts."
RUNNING = "A move is already running."
NOT_PENDING = "This agent has nothing left to move."

# Who the deploy history names for a move's redeploy: the Studio renders only the people
# and tools it knows ("owner", "agent", "token", "editor", "collaborator"), and the column
# allows only some of those. A move redeploys the version the owner deployed, so "owner".
ACTOR = "owner"

GROUPS = ("container", "copy_owed", "volume")
COUNTS = tuple(f.name for f in dataclasses.fields(legacy.CopyReport))

Group = Literal["container", "copy_owed", "volume"]
Kind = Literal["runs", "tasks"]


class MoveRunning(Exception):
    def __init__(self) -> None:
        super().__init__(RUNNING)


class NotPending(Exception):
    def __init__(self) -> None:
        super().__init__(NOT_PENDING)


@dataclass(frozen=True)
class Pending:
    project_id: str
    name: str
    slug: str
    group: Group
    kind: Kind


def _now() -> datetime:
    return datetime.now(UTC)


def _group(rt: AgentRuntime) -> Group | None:
    container = rt.deployed_container
    if container is not None and not is_native(container):
        return "container"
    if container is not None and rt.legacy_copied_at is None and rt.slug:
        return "copy_owed"
    if (
        container is None
        and rt.slug
        and rt.legacy_copied_at is None
        and rt.deployed_build_id is not None
    ):
        return "volume"
    return None


async def pending(app: Any) -> list[Pending]:
    """The agents not yet fully inside Zerolag, by group then name."""
    out: list[Pending] = []
    async with app.state.sessionmaker() as s:
        rows = (
            await s.execute(
                select(AgentRuntime, Project.title).join(
                    Project, Project.id == AgentRuntime.project_id
                )
            )
        ).all()
        for rt, title in rows:
            group = _group(rt)
            if group is None:
                continue
            build = await s.get(Build, rt.deployed_build_id) if rt.deployed_build_id else None
            kind: Kind = (
                "tasks" if build is not None and await deploy._kind(s, build) == "tasks" else "runs"
            )
            out.append(Pending(rt.project_id, title or "", rt.slug or "", group, kind))
    out.sort(key=lambda p: (GROUPS.index(p.group), p.name.lower(), p.project_id))
    return out


async def start_move(app: Any, user_id: str, project_id: str | None = None) -> str:
    """Start a move run in the background (every pending agent, or only `project_id`'s) and
    answer its id. `MoveRunning` while a move or tidy runs here; `NotPending` when the agent
    asked for has nothing left to move."""
    if getattr(app.state, "agent_move_run", None) is not None:
        raise MoveRunning
    app.state.agent_move_run = "starting"  # taken before the first await: no second run
    try:
        items = await pending(app)
        if project_id is not None:
            items = [p for p in items if p.project_id == project_id]
            if not items:
                raise NotPending
        async with app.state.sessionmaker() as s:
            run = AgentMoveRun(kind="move", started_by=user_id, project_id=project_id)
            s.add(run)
            await s.commit()
            run_id = run.id
    except BaseException:
        app.state.agent_move_run = None
        raise
    app.state.agent_move_run = run_id
    jobs.run_detached(_move_all(app, run_id, items))
    return run_id


async def _move_all(app: Any, run_id: str, items: list[Pending]) -> None:
    """Each agent in turn (one that fails doesn't stop the others), then the run's ending
    and its outcomes counted. Cut short (a shutdown), the run ends `interrupted`."""
    status = "interrupted"
    try:
        for p in items:
            try:
                await _move_one(app, run_id, p)
            except Exception:
                log.exception("could not record the move of %s", p.project_id)
        status = "done"
    finally:
        with contextlib.suppress(Exception):
            await asyncio.shield(_finish_run(app, run_id, status))
        app.state.agent_move_run = None


async def _finish_run(app: Any, run_id: str, status: str) -> None:
    async with app.state.sessionmaker() as s:
        tally = dict(
            (
                await s.execute(
                    select(AgentMove.outcome, func.count())
                    .where(AgentMove.run_id == run_id)
                    .group_by(AgentMove.outcome)
                )
            ).all()
        )
        run = await s.get(AgentMoveRun, run_id)
        if run is not None:
            run.status = status
            run.finished_at = _now()
            run.counts = tally
        await s.commit()


async def _move_one(app: Any, run_id: str, p: Pending) -> None:
    """Move one agent and record what happened in one `agent_moves` row."""
    started = _now()
    try:
        outcome, reason, counts = await _move(app, p)
    except Exception:
        log.exception("could not move %s inside Zerolag", p.project_id)
        outcome, reason, counts = "failed", UNFINISHED, {}
    async with app.state.sessionmaker() as s:
        s.add(
            AgentMove(
                run_id=run_id,
                project_id=p.project_id,
                group=p.group,
                outcome=outcome,
                reason=reason,
                counts=counts,
                started_at=started,
                finished_at=_now(),
            )
        )
        await s.commit()


async def _runtime(app: Any, project_id: str) -> AgentRuntime | None:
    async with app.state.sessionmaker() as s:
        rt = await s.scalar(select(AgentRuntime).where(AgentRuntime.project_id == project_id))
        if rt is not None:
            s.expunge(rt)
        return rt


def _busy(app: Any, rt: AgentRuntime) -> bool:
    return rt.deployed_status == "deploying" or rt.project_id in app.state.deploys


async def _move(app: Any, p: Pending) -> tuple[str, str | None, dict[str, int]]:
    rt = await _runtime(app, p.project_id)
    if rt is None or _group(rt) != p.group:
        return "nothing", None, {}  # changed since the list was read: nothing left here
    if _busy(app, rt):
        return "skipped", BUSY, {}
    if p.group == "container":
        return await _move_container(app, rt)
    if p.group == "copy_owed":
        return await _finish_copy(app, rt, p.kind)
    return await _copy_volume(app, rt, p.kind)


async def _move_container(app: Any, rt: AgentRuntime) -> tuple[str, str | None, dict[str, int]]:
    build_id = rt.deployed_build_id
    if build_id is None:
        return "skipped", CANT_RUN, {}
    try:
        await agent_config.for_build(app, build_id)
    except ValueError:
        return "skipped", CANT_RUN, {}
    before = await _rows(app, rt.project_id)
    try:
        await deploy._start_deploy(
            app, rt.project_id, rotate_key=False, build_id=build_id, actor=ACTOR
        )
    except RuntimeUnavailable:  # no Docker, no secret key, or the history unreadable
        return "failed", UNREADABLE, {}
    except HTTPException as e:
        if e.status_code == 409:  # an owner's deploy got in first
            return "skipped", BUSY, {}
        raise  # recorded as unfinished (`_move_one`)
    task = app.state.deploys.get(rt.project_id)
    await deploy.settle(app, rt.project_id)
    error = task.exception() if task is not None and task.done() and not task.cancelled() else None
    after = await _runtime(app, rt.project_id)
    counts = _delta(before, await _rows(app, rt.project_id))
    if isinstance(error, RuntimeUnavailable):  # the agent keeps serving from its container
        return "failed", UNREADABLE, counts
    if (
        after is None
        or not is_native(after.deployed_container)
        or after.legacy_copied_at is None
        or after.deployed_build_id != build_id
    ):
        return "failed", UNFINISHED, counts
    return "moved", None, counts


async def _finish_copy(
    app: Any, rt: AgentRuntime, kind: Kind
) -> tuple[str, str | None, dict[str, int]]:
    assert rt.slug is not None
    before = await _rows(app, rt.project_id)
    done = await deploy._resume_move(app, rt.project_id, rt.slug, kind)
    counts = _delta(before, await _rows(app, rt.project_id))
    if not done:
        return "failed", UNFINISHED, counts
    await _mark_copied(app, rt.project_id)
    return "moved", None, counts


async def _copy_volume(
    app: Any, rt: AgentRuntime, kind: Kind
) -> tuple[str, str | None, dict[str, int]]:
    """An undeployed agent's volume is copied; it stays undeployed. No volume (or the project
    gone: None) and a volume without the file (`NOTHING`) both leave nothing to move: the
    agent is marked copied so it isn't listed again. Tasks left unfinished on the volume stay
    `interrupted`; their endings are written by the agent's next deploy."""
    assert rt.slug is not None
    try:
        report = await legacy.copy_from_volume(
            app, rt.project_id, rt.slug, legacy.UNKNOWN_BUILD, update=False, kind=kind
        )
    except RuntimeUnavailable:
        return "failed", UNREADABLE, {}
    await _mark_copied(app, rt.project_id)
    if report is None or report is legacy.NOTHING:
        return "nothing", None, {}
    return "moved", None, dataclasses.asdict(report)


async def _mark_copied(app: Any, project_id: str) -> None:
    async with app.state.sessionmaker() as s:
        await s.execute(
            update(AgentRuntime)
            .where(AgentRuntime.project_id == project_id, AgentRuntime.legacy_copied_at.is_(None))
            .values(legacy_copied_at=_now())
        )
        await s.commit()


async def _rows(app: Any, project_id: str) -> dict[str, int]:
    """How many rows of each kind the agent's deployed scope holds now."""
    out: dict[str, int] = {}
    async with app.state.sessionmaker() as s:
        for label, model in (
            ("runs", NativeRun),
            ("conversations", NativeConversation),
            ("memories", NativeMemory),
            ("feedback", NativeFeedback),
            ("tasks", NativeTask),
        ):
            out[label] = await s.scalar(
                select(func.count())
                .select_from(model)
                .where(model.project_id == project_id, model.env == "deployed", model.session == "")
            )
        out["interrupted"] = await s.scalar(
            select(func.count())
            .select_from(NativeTask)
            .where(
                NativeTask.project_id == project_id,
                NativeTask.env == "deployed",
                NativeTask.session == "",
                NativeTask.runtime_version == legacy.CONTAINER_VERSION,
                NativeTask.status == "interrupted",
            )
        )
    return out


def _delta(before: dict[str, int], after: dict[str, int]) -> dict[str, int]:
    return {k: max(0, after.get(k, 0) - before.get(k, 0)) for k in COUNTS}


async def startup(app: Any) -> None:
    """A run this process didn't finish (the API restarted mid-run) is marked `interrupted`:
    the agents it moved stay moved, a half-moved one is finished by `deploy.startup`, and a
    new run picks up the rest."""
    app.state.agent_move_run = None
    try:
        async with app.state.sessionmaker() as s:
            await s.execute(
                update(AgentMoveRun)
                .where(AgentMoveRun.status == "running")
                .values(status="interrupted", finished_at=_now())
            )
            await s.commit()
    except Exception:
        log.exception("could not mark the interrupted agent moves")
