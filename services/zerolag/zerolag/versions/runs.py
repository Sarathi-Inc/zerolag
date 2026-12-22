"""Running an agent's saved test set on one of its versions, in the background. An AI
employee's cases replay (`employees/replay.py`) on its current version: its plan version and
learned rules.

One run per agent at a time (in this process). The results are sealed in the run's row."""

import asyncio
import logging
import math
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any

from sqlalchemy import select

from zerolag.agents import config as agent_config
from zerolag.agents.version import RUNTIME_VERSION
from zerolag.assistant.runtime import seal, unseal
from zerolag.connections.crypto import ConnectionsError
from zerolag.employees import replay
from zerolag.employees.identity import load_plan
from zerolag.generate.models import Build
from zerolag.generate.runner import (
    ATTEMPT_TIMEOUT_S,
    CapReached,
    SearchUnavailable,
    StartFailed,
    run_cases,
)
from zerolag.proxy.limits import for_coeditor
from zerolag.proxy.tokens import run_acting_for
from zerolag.runtime import agents, images
from zerolag.versions import cases as saved
from zerolag.versions import store as versions_store
from zerolag.versions.judge import judge_check
from zerolag.versions.models import AgentVersion, CaseRun
from zerolag.versions.score import score_reply

log = logging.getLogger(__name__)

BUSY = "A test run is already going for this agent."
CHECKING = "Zerolag is checking v{n} against your saved tests. Try again in a few minutes."
FAILED = "The test run couldn't finish."
INTERRUPTED = "The test run was interrupted."

# A saved run's token (and the run itself) lives 15 minutes plus two attempts' worth per case
# (a failure is rerun once), up to this cap.
RUN_BASE = timedelta(minutes=15)
RUN_MAX = timedelta(hours=6)


async def runtime_of(db: Any, build_id: str | None) -> str | None:
    """The runtime a version's saved cases run on: a chat or io build runs inside Zerolag
    (`RUNTIME_VERSION`); a task build (a subprocess or container still) and an AI employee's
    version (no build) record none."""
    if build_id is None:
        return None
    build = await db.get(Build, build_id)
    if build is None:
        return None
    plan = await agents.plan_of(db, build)
    native = agent_config.is_native_template(str(plan.get("template") or ""))
    return RUNTIME_VERSION if native else None


def run_lifetime(n_cases: int) -> timedelta:
    return min(RUN_MAX, RUN_BASE + timedelta(seconds=n_cases * 2 * ATTEMPT_TIMEOUT_S))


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


WRITING = (
    "A test run is already going for this agent: Zerolag is writing and checking its saved "
    "tests. Try again in a few minutes."
)
IMPROVING = (
    "A test run is already going for this agent: an improvement is checking its saved tests. "
    "Try again when the improvement ends."
)


async def holder(db: Any, project_id: str) -> dict[str, Any] | None:
    """What holds the agent's run slot in this process, None when it is free: `kind` is
    `test_run` (`id` its run, when it has a row), `version_check` (`version`), `improvement`
    (`id`) or `writing_tests` (its Core and Hidden tests being written and proved)."""
    if not busy(project_id):
        return None
    from zerolag.autonomy.models import AgentAutonomy  # here: autonomy imports this module
    from zerolag.improve.models import Improvement

    run_id = await db.scalar(
        select(CaseRun.id)
        .where(CaseRun.project_id == project_id, CaseRun.status == "running")
        .order_by(CaseRun.created_at.desc(), CaseRun.id.desc())
        .limit(1)
    )
    if run_id is not None:
        return {"kind": "test_run", "id": run_id}
    number = await db.scalar(
        select(AgentVersion.number)
        .where(AgentVersion.project_id == project_id, AgentVersion.check_status == "running")
        .order_by(AgentVersion.number.desc())
        .limit(1)
    )
    if number is not None:
        return {"kind": "version_check", "version": number}
    improvement = await db.scalar(
        select(Improvement.id)
        .where(Improvement.project_id == project_id, Improvement.status == "running")
        .order_by(Improvement.created_at.desc())
        .limit(1)
    )
    if improvement is not None:
        return {"kind": "improvement", "id": improvement}
    pools = await db.scalar(
        select(AgentAutonomy.pools_status).where(AgentAutonomy.project_id == project_id)
    )
    if pools == "generating":
        return {"kind": "writing_tests"}
    return {"kind": "test_run", "id": None}  # a run with no row of its own (the weekly re-run)


async def busy_detail(db: Any, project_id: str) -> str:
    """The sentence for a refused run: what holds the slot says so."""
    held = await holder(db, project_id) or {"kind": "test_run"}
    if held["kind"] == "version_check":
        return CHECKING.format(n=held["version"])
    if held["kind"] == "improvement":
        return IMPROVING
    if held["kind"] == "writing_tests":
        return WRITING
    return BUSY


def busy(project_id: str) -> bool:
    """Whether a run in this process (a saved test run or an improvement) holds the slot."""
    return project_id in _active


def start(
    app: Any,
    run_id: str,
    project_id: str,
    owner_id: str,
    build_id: str | None,
    actor_user_id: str | None = None,
    personal_token_id: str | None = None,
    payer_id: str | None = None,
) -> None:
    """Run in the background; the caller holds the slot, which the run releases.
    `actor_user_id`: the collaborator who started it (its spend counts toward the agent's
    helper allowance); `personal_token_id`: the personal token that did (its spend counts
    toward the token's cap); `payer_id`: the co-editor who did (it is spent on their own
    account and caps)."""
    work = _run(app, run_id, project_id, owner_id, build_id, actor_user_id, payer_id)
    task = asyncio.create_task(run_acting_for(personal_token_id, work))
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


async def run_saved(
    app: Any,
    project_id: str,
    owner_id: str,
    build_id: str | None,
    case_ids: list[str] | None = None,
    rules: str | None = None,
    actor_user_id: str | None = None,
    payer_id: str | None = None,
) -> list[dict[str, Any]]:
    """Run the agent's saved cases (all, or the given ids) on a build, with the judge; the
    results carry their `caseId` and `pool`. With no build (an AI employee), replay them on the
    current version's plan with `rules` (default: that version's learned rules). Short DB session
    only before the cases run. Raises ConnectionsError, CapReached, StartFailed,
    SearchUnavailable, or TimeoutError with the plain sentence when the run's own deadline
    passes. Each result carries its quality score (graded against the agent's job), cost and
    time. `actor_user_id`: the collaborator who started the run (on the run's token);
    `payer_id`: the co-editor who started it (its tokens are theirs; None: the owner's)."""
    if build_id is None:
        return await _replay_saved(
            app, project_id, owner_id, case_ids, rules, actor_user_id, payer_id
        )
    payer = payer_id or owner_id
    async with app.state.sessionmaker() as db:
        job = await _job(db, project_id)
        loaded = await saved.load_cases(db, app, project_id)
        build = await db.get(Build, build_id)
        files = await images.package_files(db, build_id)
        tools = await agents.tools_of(db, build) if build is not None else []
    loaded = _wanted(loaded, case_ids)
    lifetime = run_lifetime(len(loaded))
    try:
        async with asyncio.timeout(lifetime.total_seconds()):
            results = await run_cases(
                app,
                payer,
                files,
                [c for _, c, _ in loaded],
                lambda _result: None,
                project_id=project_id,
                tools=tools,
                judge=partial(
                    judge_check,
                    app,
                    payer,
                    project_id=project_id,
                    actor_user_id=actor_user_id,
                ),
                token_lifetime=lifetime,
                scorer=partial(
                    score_reply,
                    app,
                    payer,
                    job,
                    project_id=project_id,
                    actor_user_id=actor_user_id,
                ),
                actor_user_id=actor_user_id,
            )
    except TimeoutError:  # the run's own deadline (a case's timeout is a failed case)
        minutes = math.ceil(lifetime.total_seconds() / 60)
        raise TimeoutError(f"The test run took longer than {minutes} minutes.") from None
    return _shown(results, loaded)


def _wanted(loaded: list[tuple[str, Any, str]], case_ids: list[str] | None) -> list:
    """The loaded cases with the given ids (all when None), in saved order."""
    if case_ids is None:
        return loaded
    wanted = set(case_ids)
    return [entry for entry in loaded if entry[0] in wanted]


def _shown(results: list[Any], loaded: list[tuple[str, Any, str]]) -> list[dict[str, Any]]:
    """The results as stored and returned: each with its case's id, pool and reply."""
    return [
        {
            **r.to_dict(),
            "output": r.output,
            "caseId": loaded[r.index][0],
            "pool": loaded[r.index][2],
        }
        for r in results
    ]


async def _job(db: Any, project_id: str) -> str:
    """The agent's one-line purpose, from its latest plan ("" when it has none)."""
    job = (await saved.plan_data(db, project_id)).get("job")
    return job if isinstance(job, str) else ""


NO_VERSION = "This AI employee has no version yet. Approve its plan first."


class NoVersion(Exception):
    """An AI employee with no version (or one without a plan version). The message is plain."""


async def _replay_saved(
    app: Any,
    project_id: str,
    owner_id: str,
    case_ids: list[str] | None,
    rules: str | None,
    actor_user_id: str | None = None,
    payer_id: str | None = None,
) -> list[dict[str, Any]]:
    async with app.state.sessionmaker() as db:
        version = await versions_store.current_version(db, project_id)
        if version is None or version.prd_version is None:
            raise NoVersion(NO_VERSION)
        plan = await load_plan(db, project_id, version.prd_version)
        if rules is None:
            rules = version.rules or ""
        job = await _job(db, project_id)
        loaded = await saved.load_employee_cases(db, app, project_id)
    loaded = _wanted(loaded, case_ids)
    lifetime = run_lifetime(len(loaded))
    try:
        async with asyncio.timeout(lifetime.total_seconds()):
            results = await replay.replay_cases(
                app,
                owner_id,
                project_id,
                plan,
                rules,
                [c for _, c, _ in loaded],
                lifetime,
                scorer=partial(
                    score_reply,
                    app,
                    payer_id or owner_id,
                    job,
                    project_id=project_id,
                    actor_user_id=actor_user_id,
                ),
                actor_user_id=actor_user_id,
                payer_id=payer_id,
            )
    except TimeoutError:
        minutes = math.ceil(lifetime.total_seconds() / 60)
        raise TimeoutError(f"The test run took longer than {minutes} minutes.") from None
    return _shown(results, loaded)


async def _run(
    app: Any,
    run_id: str,
    project_id: str,
    owner_id: str,
    build_id: str | None,
    actor_user_id: str | None = None,
    payer_id: str | None = None,
) -> None:
    try:
        shown = await run_saved(
            app, project_id, owner_id, build_id, actor_user_id=actor_user_id, payer_id=payer_id
        )
        await _finish(
            app,
            run_id,
            "done",
            results=shown,
            total=len(shown),
            passed=sum(1 for r in shown if r["passed"]),
        )
    except ConnectionsError as e:
        await _finish(app, run_id, "failed", error=str(e))
    except (CapReached, StartFailed, SearchUnavailable, NoVersion) as e:
        error = str(e) or FAILED
        if payer_id is not None:  # the co-editor's own limit: no amount for either to read
            error = for_coeditor(error) or FAILED
        await _finish(app, run_id, "failed", error=error)
    except TimeoutError as e:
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


# --- the weekly re-run (Level 8) ---------------------------------------------------------------


async def last_passed(
    db: Any, settings: Any, project_id: str, version_number: int
) -> dict[str, bool]:
    """{case id: passed} from the version's last finished run; empty when it has none or its
    results can't be opened."""
    run = await db.scalar(
        select(CaseRun)
        .where(
            CaseRun.project_id == project_id,
            CaseRun.version_number == version_number,
            CaseRun.status == "done",
            CaseRun.results_json.is_not(None),
        )
        .order_by(CaseRun.finished_at.desc(), CaseRun.created_at.desc())
        .limit(1)
    )
    if run is None or run.results_json is None:
        return {}
    try:
        results = unseal(run.results_json, settings)
    except (ConnectionsError, ValueError):
        return {}
    if not isinstance(results, list):
        return {}
    return {
        str(r["caseId"]): bool(r.get("passed"))
        for r in results
        if isinstance(r, dict) and r.get("caseId")
    }


async def store_run(
    app: Any, project_id: str, owner_id: str, version_number: int, results: list[dict[str, Any]]
) -> str:
    """Store a finished run of the version's saved cases (the agent's weekly re-run, the
    release check) as the owner's own runs are stored; returns its id. A built version's run
    (a chat or io agent: it ran inside Zerolag) records the runtime it ran on."""
    now = datetime.now(UTC)
    async with app.state.sessionmaker() as s:
        build_id = await s.scalar(
            select(AgentVersion.build_id).where(
                AgentVersion.project_id == project_id, AgentVersion.number == version_number
            )
        )
        run = CaseRun(
            project_id=project_id,
            owner_id=owner_id,
            version_number=version_number,
            status="done",
            runtime_version=await runtime_of(s, build_id),
            results_json=seal(results, app.state.settings),
            total=len(results),
            passed=sum(1 for r in results if r.get("passed")),
            created_at=now,
            finished_at=now,
        )
        s.add(run)
        await s.commit()
        return run.id
