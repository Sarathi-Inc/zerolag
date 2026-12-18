"""Reverting an agent to an earlier version: the owner's one-click Revert and the watcher's
rollback (Level 8) run the same code.

Pin the version, close the stale improvements and mark the undone feedback reverted, note it
in the Changes list (`actor` "agent" for a rollback, with its `reason`), record the move in the
deploy history for an AI employee (its jobs read the pinned rules from now), then redeploy a
deployed agent with `actor`. A failed redeploy leaves the version pinned, as an approval does.
The owner's personal token (`actor` "token") reverts as the owner does, recorded as "token".

The owner's Revert away from a current `improve` version whose rules watch is still open counts
as undoing that release: the watch closes `undone` and the agent is demoted."""

import logging
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select

from zerolag.autonomy import history
from zerolag.autonomy.models import ReleaseWatch
from zerolag.builder.models import Project
from zerolag.employees.models import Employee
from zerolag.feedback import store as feedback_store
from zerolag.generate.build import build_running, busy_message
from zerolag.improve import store as improve_store
from zerolag.runtime import deploy, preview
from zerolag.runtime.models import AgentRuntime
from zerolag.runtime.target import RuntimeUnavailable
from zerolag.versions import store
from zerolag.versions.models import AgentVersion

log = logging.getLogger(__name__)

PEOPLE = ("owner", "token")  # a person's revert (the owner's own, or their personal token's)

REVERTED_REASON = "The agent was reverted."
OLDER_PLAN = "That version used an older plan. Change the plan in the builder instead."
MOVED = "The agent's current version changed meanwhile."
ROLLED_BACK = "Rolled back to v{p} by itself: {sentence}"


class Refused(Exception):
    """The revert can't be done: `status` and a plain `detail` for the route. `busy` when a
    build or deploy is going (the watcher tries again on its next tick)."""

    def __init__(self, status: int, detail: str, busy: bool = False, moved: bool = False):
        super().__init__(detail)
        self.status, self.detail, self.busy, self.moved = status, detail, busy, moved


async def _write_back(app: Any, item_ids: list[str]) -> None:
    """Tell callers' agents the new statuses now (the sync does it otherwise)."""
    for item_id in item_ids:
        try:
            await feedback_store.write_back(app, item_id)
        except Exception:
            log.warning("couldn't write a feedback status back to an agent", exc_info=True)


async def _undo_watch(db: Any, app: Any, project_id: str, current: AgentVersion | None) -> None:
    """The owner reverts away from a watched rules release: it closes `undone`, and the agent
    is demoted as after any rollback."""
    if current is None or current.kind != "improve":
        return
    watch = await db.scalar(
        select(ReleaseWatch)
        .where(
            ReleaseWatch.project_id == project_id,
            ReleaseWatch.stage != "closed",
            ReleaseWatch.kind == "rules",
            ReleaseWatch.version_number == current.number,
        )
        .with_for_update()
    )
    if watch is None:
        return
    from zerolag.autonomy import store as autonomy_store

    now = datetime.now(UTC)
    watch.stage, watch.outcome, watch.closed_at = "closed", "undone", now
    await autonomy_store.demote(db, project_id, now, settings=app.state.settings)


async def revert_to(
    app: Any,
    project_id: str,
    number: int,
    actor: str,
    reason: str | None,
    *,
    expect_current: int | None = None,
) -> None:
    """Make version `number` the current one (see the module). With `expect_current` (a
    rollback), nothing changes unless that version is still the current one, checked under
    the project lock: a move the owner made meanwhile always stands (`Refused` with `moved`).
    Raises `Refused`."""
    async with app.state.sessionmaker() as db:
        project = await db.get(Project, project_id, with_for_update=True)
        if project is None:
            raise Refused(404, "No such agent.")
        # a build starting now waits for this lock, then is seen
        if build_running(project.id) or project.status == "building":
            raise Refused(409, busy_message(project.id), busy=True)
        if project.id in app.state.deploys:
            raise Refused(409, deploy.BUSY_MESSAGE, busy=True)
        version = await db.scalar(
            select(AgentVersion).where(
                AgentVersion.project_id == project.id, AgentVersion.number == number
            )
        )
        if version is None:
            raise Refused(404, f"No version {number} for this agent.")
        current = await store.current_version(db, project.id)
        if expect_current is not None and (current is None or current.number != expect_current):
            raise Refused(409, MOVED, moved=True)
        if current is not None and current.id == version.id:
            raise Refused(409, f"v{number} is already the current version.")
        employee = version.build_id is None
        if employee:
            runs_on = await db.scalar(
                select(Employee.prd_version).where(Employee.project_id == project.id)
            )
            if version.prd_version != runs_on:
                raise Refused(409, OLDER_PLAN)
        # Pinned, noted and the undone feedback moved in this locked transaction, before the
        # redeploy: a failed redeploy leaves this version current, as an approval does.
        moved = await improve_store.close_stale(db, project.id, REVERTED_REASON)
        moved += await improve_store.mark_reverted(db, project.id, number)
        project.current_version_id = version.id
        summary = (
            f"Reverted to v{number}."
            if actor in PEOPLE
            else ROLLED_BACK.format(p=number, sentence=reason or "")
        )
        await store.record_change(
            db,
            project.id,
            project.owner_id,
            "revert",
            summary,
            number,
            actor=actor,
            reason=reason,
        )
        if actor in PEOPLE:
            await _undo_watch(db, app, project.id, current)
        if employee:  # its jobs read the pinned rules from now
            await history.record_live(
                db,
                project.id,
                project.owner_id,
                version.number,
                None,
                actor,
                rollback=actor == "agent",  # the agent reverts only to roll back
            )
        runtime = await db.scalar(select(AgentRuntime).where(AgentRuntime.project_id == project.id))
        deployed = runtime is not None and runtime.deployed_status == "running"
        build_id = version.build_id
        await db.commit()  # hold no lock or connection while the agent redeploys
    await _write_back(app, moved)
    if employee:
        return
    await preview.stop_preview(app, project_id)  # the next Test message starts on this build
    if deployed:
        try:
            # "owner" is the default (the owner's redeploy is called as it always was)
            moved_by: dict[str, Any] = {} if actor == "owner" else {"actor": actor}
            if actor == "agent":
                moved_by["rollback"] = True
            await deploy._start_deploy(app, project_id, False, build_id=build_id, **moved_by)
        except deploy._NotReady:
            raise Refused(409, deploy.NOT_READY_MESSAGE) from None
        except RuntimeUnavailable as e:
            raise Refused(503, str(e)) from None
