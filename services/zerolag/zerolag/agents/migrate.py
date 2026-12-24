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
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from types import SimpleNamespace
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
from zerolag.proxy.tokens import hash_token
from zerolag.runtime import deploy, images
from zerolag.runtime.models import AgentRuntime
from zerolag.runtime.target import (
    RuntimeUnavailable,
    VolumeNotTheAgents,
    container_name,
    volume_name,
)

log = logging.getLogger(__name__)

BUSY = "Someone is deploying this agent; move it again in a minute."
CANT_RUN = "This version can't run inside Zerolag. Open the agent and deploy a newer version."
UNREADABLE = "Its history couldn't be read, so it stays where it is."
UNFINISHED = "The move didn't finish; it will be retried when Zerolag next starts."
STAYS = "The move didn't finish, so it stays where it is. Try moving it again."
NOT_YOURS = "Its old storage belongs to another agent, so it was left alone."
TIDY_FAILED = "Its old storage couldn't be removed; tidy again to retry."
RUNNING = "A move is already running."
NOT_PENDING = "This agent has nothing left to move."
NO_DOCKER = "This copy of Zerolag can't reach Docker, so nothing can be moved from here."
NEW_KEY = (
    "It was moved, but its old key couldn't be kept. Open the agent, rotate its key and give "
    "the new one to the apps that use it."
)
GONE = (
    "Its container is gone and its key or webhook secret can't be read. Deploy it from the "
    "agent's page instead."
)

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


class NoDocker(Exception):
    def __init__(self) -> None:
        super().__init__(NO_DOCKER)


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


def _check_docker(app: Any) -> None:
    if not getattr(app.state.target, "reaches_docker", False):
        raise NoDocker


async def start_move(app: Any, user_id: str, project_id: str | None = None) -> str:
    """Start a move run in the background (every pending agent, or only `project_id`'s) and
    answer its id. `MoveRunning` while a move or tidy runs here; `NotPending` when the agent
    asked for has nothing left to move; `NoDocker` without a Docker daemon behind the target;
    `deploy.SecretKeyMissing` without ZEROLAG_SECRET_KEY (a move redeploys, which seals keys)."""
    _check_docker(app)
    deploy.check_secret_key(app.state.settings)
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


async def start_tidy(app: Any, user_id: str) -> str:
    """Start a tidy run in the background and answer its id: for each agent whose move is
    complete, its old data volume and images are removed; then the Try volumes and the
    deployed containers no agent owns. Shares the one-run-at-a-time guard with a move
    (`MoveRunning` while either runs here); `NoDocker` without a Docker daemon."""
    _check_docker(app)
    if getattr(app.state, "agent_move_run", None) is not None:
        raise MoveRunning
    app.state.agent_move_run = "starting"
    try:
        async with app.state.sessionmaker() as s:
            run = AgentMoveRun(kind="tidy", started_by=user_id)
            s.add(run)
            await s.commit()
            run_id = run.id
    except BaseException:
        app.state.agent_move_run = None
        raise
    app.state.agent_move_run = run_id
    jobs.run_detached(_tidy_all(app, run_id))
    return run_id


async def _tidy_all(app: Any, run_id: str) -> None:
    status = "interrupted"
    counts: dict[str, int] = {"try_volumes": 0, "orphan_containers": 0}
    try:
        try:
            # Orphan containers first: one can hold an image an agent's tidy would remove.
            counts = await _tidy_shared(app)
            for project_id, slug in await _tidyable(app):
                try:
                    await _tidy_one(app, run_id, project_id, slug)
                except Exception:
                    log.exception("could not record the tidy of %s", project_id)
        except Exception:
            log.exception("could not tidy")
        status = "done"
    finally:
        with contextlib.suppress(Exception):
            await asyncio.shield(_finish_run(app, run_id, status, counts))
        app.state.agent_move_run = None


async def _tidyable(app: Any) -> list[tuple[str, str]]:
    """The agents whose move is complete (history copied, no container serving them): only
    these ever lose their old storage."""
    async with app.state.sessionmaker() as s:
        rows = await s.execute(
            select(AgentRuntime.project_id, AgentRuntime.slug, AgentRuntime.deployed_container)
            .where(AgentRuntime.slug.is_not(None), AgentRuntime.legacy_copied_at.is_not(None))
            .order_by(AgentRuntime.slug)
        )
        return [(pid, slug) for pid, slug, c in rows if c is None or is_native(c)]


async def _tidy_one(app: Any, run_id: str, project_id: str, slug: str) -> None:
    started = _now()
    outcome, reason, counts = "tidied", None, {"volumes": 0, "images": 0}
    try:
        counts["volumes"] = int(
            await app.state.target.remove_data_volume(volume_name(slug), project_id=project_id)
        )
        async with app.state.sessionmaker() as s:
            builds = list(await s.scalars(select(Build.id).where(Build.project_id == project_id)))
        for build_id in builds:
            tag = images.image_tag(slug, build_id)
            try:
                removed = await app.state.target.remove_image(tag)
            except RuntimeUnavailable:
                raise
            except Exception:  # noqa: BLE001 - e.g. Docker's 409 (a stopped container uses it)
                log.warning("could not remove the image %s", tag)  # the tag only
                outcome, reason = "failed", TIDY_FAILED
                continue
            counts["images"] += int(removed)
            app.state.agent_images.discard(tag)  # gone (or never there)
    except VolumeNotTheAgents:
        outcome, reason = "failed", NOT_YOURS
    except RuntimeUnavailable:
        return  # no Docker here: nothing to tidy, nothing to report
    except Exception:
        log.exception("could not tidy %s", project_id)
        outcome, reason = "failed", TIDY_FAILED
    if outcome == "tidied" and not any(counts.values()):
        return  # nothing left of it: no row
    async with app.state.sessionmaker() as s:
        s.add(
            AgentMove(
                run_id=run_id,
                project_id=project_id,
                group="tidy",
                outcome=outcome,
                reason=reason,
                counts=counts,
                started_at=started,
                finished_at=_now(),
            )
        )
        await s.commit()


async def _tidy_shared(app: Any) -> dict[str, int]:
    """Try volumes (nothing else uses them: a fresh session starts with none) and the deployed
    containers no container-served or deploying agent owns. One Docker error on a volume or on
    the containers doesn't stop the rest; only what was removed is counted."""
    out = {"try_volumes": 0, "orphan_containers": 0}
    target = app.state.target
    try:
        names = await target.preview_volumes()
    except RuntimeUnavailable:
        log.info("no Docker daemon: nothing to tidy")
        return out
    except Exception:  # noqa: BLE001 - one Docker error must not stop the rest
        log.warning("could not list the Try volumes")
        names = []
    for name in names:
        try:
            await target.remove_volume(name)
            out["try_volumes"] += 1
        except Exception:  # noqa: BLE001 - the name only is logged
            log.warning("could not remove the Try volume %s", name)
    keep: set[str] = set()
    async with app.state.sessionmaker() as s:
        for rt in await s.scalars(select(AgentRuntime)):
            if rt.deployed_container is not None and not is_native(rt.deployed_container):
                keep.add(rt.deployed_container)
            if rt.slug and _busy(app, rt):
                keep.add(container_name("deployed", rt.slug))
            if rt.slug and is_native(rt.deployed_container) and rt.legacy_copied_at is None:
                # served inside Zerolag, its old container kept until the copy works
                # (`deploy.startup`, `deploy._resume_move`)
                keep.add(container_name("deployed", rt.slug))
    try:
        out["orphan_containers"] = await target.remove_orphans("deployed", keep)
    except Exception:  # noqa: BLE001 - the tidy goes on
        log.warning("could not remove the deployed containers no agent owns")
    return out


async def _finish_run(
    app: Any, run_id: str, status: str, counts: dict[str, int] | None = None
) -> None:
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
            run.counts = tally if counts is None else counts
        await s.commit()


async def _move_one(app: Any, run_id: str, p: Pending) -> None:
    """Move one agent and record what happened in one `agent_moves` row."""
    started = _now()
    try:
        outcome, reason, counts = await _move(app, p)
    except Exception:
        log.exception("could not move %s inside Zerolag", p.project_id)
        outcome, reason, counts = "failed", await _unfinished(app, p.project_id), {}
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


async def _unfinished(app: Any, project_id: str) -> str:
    """Why a move ended without finishing: retried at the next startup only when the agent
    is served inside Zerolag with its copy still owed (what `deploy.startup` retries);
    otherwise it is still on its old container."""
    try:
        rt = await _runtime(app, project_id)
    except Exception:  # noqa: BLE001 - a reason is still owed
        return STAYS
    owed = rt is not None and is_native(rt.deployed_container) and rt.legacy_copied_at is None
    return UNFINISHED if owed else STAYS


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
    async with app.state.sessionmaker() as s:
        build = await s.get(Build, build_id)
        # A build the redeploy would put in a container again is no move.
        if build is None or not await deploy._native(s, build):
            return "skipped", CANT_RUN, {}
        kind = await deploy._kind(s, build)
    if not await _keys_readable(app, rt, kind):
        return "skipped", GONE, {}
    before = await _rows(app, rt.project_id)
    started: list[asyncio.Task[Any]] = []  # the deploy's task, taken before it can finish
    try:
        _rt, new_key, new_secret = await deploy._start_deploy(
            app, rt.project_id, rotate_key=False, build_id=build_id, actor=ACTOR, task_out=started
        )
    except RuntimeUnavailable:  # no Docker, no secret key, or the history unreadable
        return "failed", UNREADABLE, {}
    except HTTPException as e:
        if e.status_code == 409:  # an owner's deploy got in first
            return "skipped", BUSY, {}
        raise  # recorded as unfinished (`_move_one`)
    task = started[0] if started else None
    if task is not None:
        await _wait(task)
    error = task.exception() if task is not None and task.done() and not task.cancelled() else None
    after = await _runtime(app, rt.project_id)
    counts = _delta(before, await _rows(app, rt.project_id))
    if isinstance(error, RuntimeUnavailable):  # the agent keeps serving from its container
        return "failed", UNREADABLE, counts
    if after is None or not is_native(after.deployed_container):
        return "failed", STAYS, counts  # still served by its old container
    if new_key is not None or new_secret is not None:
        return "failed", NEW_KEY, counts  # live inside Zerolag, but its apps need the new one
    if after.legacy_copied_at is None:
        return "failed", UNFINISHED, counts  # inside Zerolag, its copy owed: retried at startup
    return "moved", None, counts


async def _wait(task: "asyncio.Task[Any]") -> None:
    """Wait for the move's deploy to end, however it ends. Unlike `deploy.settle`, a cancel
    of this run (a shutdown) is never swallowed: it goes on up, and no other agent starts."""
    try:
        await asyncio.shield(task)
    except asyncio.CancelledError:
        current = asyncio.current_task()
        if current is not None and current.cancelling():
            raise  # this run is cancelled, not only the deploy
    except Exception:  # noqa: BLE001, S110 - read from the task by the caller
        pass


async def _keys_readable(app: Any, rt: AgentRuntime, kind: str) -> bool:
    """Whether the redeploy can keep the agent's key (and a task agent's webhook secret): from
    its container, or, once that is gone, from what is sealed on its record. A move never
    makes a new key that nobody would see."""
    container = rt.deployed_container
    assert container is not None
    try:
        if await app.state.target.status(container) != "missing":
            return True  # read from the container by the redeploy, as for any agent
    except RuntimeUnavailable:
        return True  # the redeploy refuses it with its own reason
    found = await deploy.sealed_env(app, rt.project_id)
    key = found.get("AGENT_API_KEY", "")
    if not key or rt.agent_key_hash is None or hash_token(key) != rt.agent_key_hash:
        return False
    return kind != "tasks" or deploy._webhook_secret_ok(found.get("WEBHOOK_SECRET", ""))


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


# --- the read-only report: `python -m zerolag.agents.migrate` ---------------------------------


async def latest_moves(s: Any) -> list[tuple[AgentMove, str | None]]:
    """Each agent's latest move row across every move run (a tidy's rows aside), with its
    agent's title, oldest first: one agent moved, then another, then Move all all show."""
    latest = (
        select(AgentMove.id)
        .join(AgentMoveRun, AgentMoveRun.id == AgentMove.run_id)
        .where(AgentMoveRun.kind == "move")
        .order_by(AgentMove.project_id, AgentMove.started_at.desc(), AgentMove.id.desc())
        .distinct(AgentMove.project_id)
    )
    rows = await s.execute(
        select(AgentMove, Project.title)
        .join(Project, Project.id == AgentMove.project_id)
        .where(AgentMove.id.in_(latest))
        .order_by(AgentMove.started_at, AgentMove.id)
    )
    return [(m, title) for m, title in rows]


async def report(sessionmaker: Any, out: Callable[[str], Any] = print) -> int:
    """Print what is pending, the latest run (a tidy's rows) and each agent's latest move
    across move runs (from the database only); 1 while
    container-served agents remain, so a release script can check before plan 3b."""
    app = SimpleNamespace(state=SimpleNamespace(sessionmaker=sessionmaker))
    items = await pending(app)
    out(f"{len(items)} agent{'' if len(items) == 1 else 's'} not yet fully inside Zerolag.")
    for p in items:
        out(f"  {p.group}: {p.name or p.slug} ({p.slug})")
    async with sessionmaker() as s:
        run = await s.scalar(select(AgentMoveRun).order_by(AgentMoveRun.started_at.desc()))
        if run is None:
            out("No move or tidy run yet.")
        else:
            out(f"Latest run: {run.kind}, {run.status}, {run.counts}")
            rows: list[tuple[AgentMove, str | None]] = []
            if run.kind == "tidy":
                rows = list(
                    await s.execute(
                        select(AgentMove, Project.title)
                        .join(Project, Project.id == AgentMove.project_id)
                        .where(AgentMove.run_id == run.id)
                        .order_by(AgentMove.started_at)
                    )
                )
            _print_rows(rows, out)
            moves = await latest_moves(s)
            if moves:
                out("Each agent's latest move:")
                _print_rows(moves, out)
    left = sum(1 for p in items if p.group == "container")
    if left:
        out(f"{left} agent{'' if left == 1 else 's'} still served by a container.")
    return 1 if left else 0


def _print_rows(rows: Any, out: Callable[[str], Any]) -> None:
    for m, title in rows:
        why = f" ({m.reason})" if m.reason else ""
        out(f"  {m.outcome}: {title or m.project_id} [{m.group}]{why}")


async def _main() -> int:
    from zerolag.config import Settings
    from zerolag.db import make_engine, make_sessionmaker

    engine = make_engine(Settings().database_url, pool_size=2, max_overflow=0)
    try:
        return await report(make_sessionmaker(engine))
    finally:
        await engine.dispose()


if __name__ == "__main__":
    sys.exit(asyncio.run(_main()))
