"""Running an agent's saved test set on one of its versions, in the background.

One run per agent at a time (in this process). The results are sealed in the run's row."""

import asyncio
import logging
from datetime import UTC, datetime
from functools import partial
from typing import Any

from sqlalchemy import select

from zerolag.assistant.runtime import seal
from zerolag.connections.crypto import ConnectionsError
from zerolag.generate.models import Build
from zerolag.generate.runner import CapReached, SearchUnavailable, StartFailed, run_cases
from zerolag.runtime import agents, images
from zerolag.versions import cases as saved
from zerolag.versions.judge import judge_check
from zerolag.versions.models import CaseRun

log = logging.getLogger(__name__)

BUSY = "A test run is already going for this agent."
FAILED = "The test run couldn't finish."
INTERRUPTED = "The test run was interrupted."

_active: set[str] = set()  # project ids with a run going
_tasks: set["asyncio.Task[None]"] = set()


def reserve(project_id: str) -> bool:
    """Claim the agent's one run slot; False when a run already holds it."""
    if project_id in _active:
        return False
    _active.add(project_id)
    return True


def release(project_id: str) -> None:
    _active.discard(project_id)


def start(app: Any, run_id: str, project_id: str, owner_id: str, build_id: str) -> None:
    """Run in the background; the caller holds the slot, which the run releases."""
    task = asyncio.create_task(_run(app, run_id, project_id, owner_id, build_id))
    _tasks.add(task)  # a strong reference while it runs
    task.add_done_callback(_tasks.discard)
    # Also frees the slot for a task cancelled before it started (its body never ran).
    task.add_done_callback(lambda _t: release(project_id))


async def wait_idle() -> None:
    """Wait for every run going in this process (tests)."""
    while _tasks:
        await asyncio.gather(*list(_tasks), return_exceptions=True)


async def _finish(
    app: Any,
    run_id: str,
    status: str,
    *,
    results: list[dict[str, Any]] | None = None,
    total: int = 0,
    passed: int = 0,
    error: str | None = None,
) -> None:
    try:
        async with app.state.sessionmaker() as s:
            run = await s.get(CaseRun, run_id)
            if run is None:  # the agent was deleted meanwhile
                return
            run.status = status
            run.total, run.passed, run.error = total, passed, error
            if results is not None:
                run.results_json = seal(results, app.state.settings)
            run.finished_at = datetime.now(UTC)
            await s.commit()
    except Exception:
        # The row stays `running`; a read finds no live run and ends it as interrupted.
        log.exception("could not store the result of saved test run %s", run_id)


async def _run(app: Any, run_id: str, project_id: str, owner_id: str, build_id: str) -> None:
    try:
        async with app.state.sessionmaker() as db:
            loaded = await saved.load_cases(db, app, project_id)
            build = await db.get(Build, build_id)
            files = await images.package_files(db, build_id)
            tools = await agents.tools_of(db, build) if build is not None else []
        ids = [cid for cid, _ in loaded]
        results = await run_cases(
            app,
            owner_id,
            files,
            [c for _, c in loaded],
            lambda _result: None,
            project_id=project_id,
            tools=tools,
            judge=partial(judge_check, app, owner_id),
        )
        shown = [{**r.to_dict(), "caseId": ids[r.index]} for r in results]
        await _finish(
            app,
            run_id,
            "done",
            results=shown,
            total=len(shown),
            passed=sum(1 for r in results if r.passed),
        )
    except ConnectionsError as e:
        await _finish(app, run_id, "failed", error=str(e))
    except (CapReached, StartFailed, SearchUnavailable) as e:
        await _finish(app, run_id, "failed", error=str(e) or FAILED)
    except asyncio.CancelledError:  # a shutdown: end the row, then let the cancel go on
        await asyncio.shield(_finish(app, run_id, "failed", error=INTERRUPTED))
        raise
    except Exception:
        log.exception("saved test run %s failed", run_id)
        await _finish(app, run_id, "failed", error=FAILED)


async def fail_interrupted(db: Any, project_id: str) -> None:
    """Rows left `running` by a process that died (none is running here) become failed."""
    rows = await db.scalars(
        select(CaseRun).where(CaseRun.project_id == project_id, CaseRun.status == "running")
    )
    for run in rows:
        run.status, run.error, run.finished_at = "failed", INTERRUPTED, datetime.now(UTC)


def end_if_interrupted(run: CaseRun) -> bool:
    """End a `running` row that no run in this process owns; True when it was changed.
    The caller commits."""
    if run.status != "running" or run.project_id in _active:
        return False
    run.status, run.error, run.finished_at = "failed", INTERRUPTED, datetime.now(UTC)
    return True
