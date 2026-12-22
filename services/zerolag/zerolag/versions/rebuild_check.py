"""An owner's rebuild, checked against the saved tests, as a warning (Level 8).

When a chat or io agent gets a new plan version and already had a built version, and it has
saved tests, the new version's check is marked `pending`. The check runs every saved case once
on the version it replaced and once on the new build, compares them with the release gate, and
keeps only what the owner should hear about: a core test broken, tests that passed before now
failing, lower quality, or over 20% more cost or time. It never blocks a deploy; the result is
stored sealed on the version and shown with it.

The check holds the agent's one run slot (`versions.runs`). When the slot is busy it stays
`pending` for the watcher to start later; a check found `running` at startup goes back to
`pending`. AI employees' plan changes aren't checked yet."""

import asyncio
import logging
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.assistant.runtime import seal
from zerolag.connections.crypto import ConnectionsError
from zerolag.feedback import store as feedback_store
from zerolag.generate.models import Build
from zerolag.improve.gate import GateInputs, evaluate_gate
from zerolag.improve.run import _comparison, _live_entries
from zerolag.versions import runs
from zerolag.versions.models import AgentVersion
from zerolag.versions.runs import run_saved

log = logging.getLogger(__name__)

# The gate's rules an owner's rebuild is warned about; the rest (gain, reach, size, clean,
# anchors) are about an improver's proposal, not an owner's own change.
WARNING_RULES = ("core", "regression", "quality", "cost_time")

_tasks: set["asyncio.Task[None]"] = set()


async def mark_pending(db: AsyncSession, version: AgentVersion, base_number: int) -> None:
    """Mark `version` to be checked against version `base_number`; an older version still
    waiting for its check isn't checked any more (the owner moved past it). The caller
    commits."""
    await db.execute(
        update(AgentVersion)
        .where(
            AgentVersion.project_id == version.project_id,
            AgentVersion.check_status == "pending",
            AgentVersion.id != version.id,
        )
        .values(check_status="none", check_base=None, check_ciphertext=None)
    )
    version.check_status = "pending"
    version.check_base = base_number
    version.check_ciphertext = None


def start(
    app: Any,
    project_id: str,
    version_number: int,
    *,
    owner_id: str | None = None,
    payer_id: str | None = None,
) -> None:
    """Run the check in the background (it stays `pending` when the run slot is busy). With
    `owner_id`, the agent's Hidden and Core tests are written first when that is due (a new
    plan version): both need the agent's one run slot, so they run one after the other.
    `payer_id`: the co-editor whose rebuild it is; both are on their account (a check the
    watcher starts later, after a busy slot or a restart, is on the payer stored on the new
    build)."""
    task = asyncio.create_task(
        _pools_then_check(app, project_id, version_number, owner_id, payer_id)
    )
    _tasks.add(task)  # a strong reference while it runs
    task.add_done_callback(_tasks.discard)


def _payer_kw(payer_id: str | None) -> dict[str, str]:
    return {} if payer_id is None else {"payer_id": payer_id}


async def _pools_then_check(
    app: Any,
    project_id: str,
    version_number: int,
    owner_id: str | None,
    payer_id: str | None = None,
) -> None:
    if owner_id is not None:
        from zerolag.autonomy import pools  # pools run the agent, which imports the build

        await pools.generate_if_due(app, project_id, owner_id, **_payer_kw(payer_id))
    await run_check(app, project_id, version_number, payer_id)


async def wait_idle() -> None:
    """Wait for every check going in this process (tests)."""
    while _tasks:
        await asyncio.gather(*list(_tasks), return_exceptions=True)


async def stop_all() -> None:
    """Cancel every check going in this process and wait (app shutdown); each goes back to
    `pending`."""
    tasks = list(_tasks)
    for t in tasks:
        t.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


async def recover(app: Any) -> None:
    """At startup: a check left `running` by a restart goes back to `pending`."""
    async with app.state.sessionmaker() as db:
        await db.execute(
            update(AgentVersion)
            .where(AgentVersion.check_status == "running")
            .values(check_status="pending")
        )
        await db.commit()


async def _version(db: AsyncSession, project_id: str, number: int) -> AgentVersion | None:
    return await db.scalar(
        select(AgentVersion).where(
            AgentVersion.project_id == project_id, AgentVersion.number == number
        )
    )


async def _set(app: Any, version_id: str, status: str, sealed: str | None = None) -> None:
    async with app.state.sessionmaker() as db:
        version = await db.get(AgentVersion, version_id)
        if version is None:
            return
        version.check_status = status
        version.check_ciphertext = sealed
        await db.commit()


def compare(base: list[dict[str, Any]], new: list[dict[str, Any]]) -> dict[str, Any]:
    """The sealed result for one check: {scorecard, warnings}, from each saved case's result
    on the base version and on the new build (one run each)."""
    live = _live_entries(base)
    candidate = {e["caseId"]: {**e, "regression": False} for e in _live_entries(new) if e["caseId"]}
    by_id = {e["caseId"]: e for e in live}
    for cid, c in candidate.items():
        b = by_id.get(cid)
        c["regression"] = c["pool"] != "core" and b is not None and b["passed"] and not c["passed"]
    verdict = evaluate_gate(
        GateInputs(
            entries=_comparison(live, candidate),
            ops=[],
            rules_chars=0,
            anchors=None,
            same_reach=True,
            rule_problem=None,
        )
    )
    failed = verdict.scorecard.get("failed") or []
    return {
        "scorecard": verdict.scorecard,
        "warnings": [r for r in WARNING_RULES if r in failed],
    }


async def run_check(
    app: Any, project_id: str, version_number: int, payer_id: str | None = None
) -> None:
    """Check version `version_number` against its base when it is `pending` and the agent's
    run slot is free (`payer_id`: the co-editor whose rebuild it is; None: whoever started the
    new build, as stored on it, else the owner). Never raises; a failure records `failed`
    with no detail."""
    try:
        async with app.state.sessionmaker() as db:
            version = await _version(db, project_id, version_number)
            if version is None or version.check_status != "pending":
                return
            if not runs.reserve(project_id):  # left pending: the watcher starts it later
                return
            version_id = version.id
    except Exception:
        log.exception("could not start the rebuild check of project %s", project_id)
        return
    try:
        await _check_held(app, project_id, version_id, payer_id)
    finally:
        runs.release(project_id)


async def _check_held(
    app: Any, project_id: str, version_id: str, payer_id: str | None = None
) -> None:
    try:
        async with app.state.sessionmaker() as db:
            version = await db.get(AgentVersion, version_id)
            if version is None or version.check_status != "pending":
                return
            base = (
                await _version(db, project_id, version.check_base)
                if version.check_base is not None
                else None
            )
            version.check_status = "running"
            owner_id, new_build = version.owner_id, version.build_id
            base_build = base.build_id if base is not None else None
            if payer_id is None and new_build is not None:
                # a check the watcher starts: on the person who started the build (still them
                # after losing access: it's work they started; NULL once their account is gone)
                payer_id = await db.scalar(select(Build.payer_id).where(Build.id == new_build))
            await db.commit()
        if new_build is None or base_build is None:
            await _set(app, version_id, "failed")
            return
        paid = _payer_kw(payer_id)
        on_base = await run_saved(app, project_id, owner_id, base_build, **paid)
        on_new = await run_saved(app, project_id, owner_id, new_build, **paid)
        sealed = seal(compare(on_base, on_new), app.state.settings)
    except asyncio.CancelledError:  # a shutdown: the watcher starts it again
        await asyncio.shield(_quiet_set(app, version_id, "pending"))
        raise
    except Exception:
        log.exception("the rebuild check of project %s failed", project_id)
        await _quiet_set(app, version_id, "failed")
        return
    await _quiet_set(app, version_id, "done", sealed)


async def _quiet_set(app: Any, version_id: str, status: str, sealed: str | None = None) -> None:
    try:
        await _set(app, version_id, status, sealed)
    except Exception:
        log.exception("could not record a rebuild check's status")


def check_json(version: AgentVersion, settings: Any) -> dict[str, Any] | None:
    """The check shown with a version: {status, warnings, scorecard}; None when the version
    isn't checked. A result that can't be opened shows as done with nothing in it."""
    if version.check_status == "none":
        return None
    out: dict[str, Any] = {"status": version.check_status, "warnings": [], "scorecard": None}
    if version.check_status == "done" and version.check_ciphertext:
        try:
            data = feedback_store.open_sealed(version.check_ciphertext, settings)
        except ConnectionsError:
            return out
        if isinstance(data, dict):
            warnings = data.get("warnings")
            out["warnings"] = (
                [str(w) for w in warnings if w in WARNING_RULES]
                if isinstance(warnings, list)
                else []
            )
            card = data.get("scorecard")
            out["scorecard"] = card if isinstance(card, dict) else None
    return out
