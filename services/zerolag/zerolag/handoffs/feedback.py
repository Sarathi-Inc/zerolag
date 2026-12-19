"""A sent-back hand-off is feedback for its member: a thumbs-down on the member's run, with the
caller's "what to fix" as the correction (`source="handoff"`, `origin="handoff"`).

It goes through the member's feedback inbox like a caller's rating: sorted by the small model
(`sorter.start`), and a drafted case waits for the owner. Level 8 always asks about a change
learned from it (`autonomy.decide.ask_reason`). At most one item per sent-back hand-off (a
unique `feedback_items.handoff_id`), so a retried tool step adds nothing.

The run is the member's: an AI employee's hand-off job, or the deployed agent's own run id
(kept in the hand-off's sealed result). Only for the member owner's own hand-offs: a send-back
in another person's run of a shared lead records nothing.
"""

import contextvars
import logging
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from zerolag.assistant import runtime as jobs
from zerolag.builder.models import Project
from zerolag.connections.crypto import ConnectionsError
from zerolag.employees import feedback as employee_feedback
from zerolag.feedback import sorter, store
from zerolag.feedback.models import FeedbackItem
from zerolag.handoffs import to_agent
from zerolag.handoffs.models import Handoff

log = logging.getLogger(__name__)

SOURCE = "handoff"


def _run_id(handoff: Handoff, result: dict) -> str | None:
    """The member's run, or None when it isn't known (no item is recorded then)."""
    if handoff.callee_kind == "employee":
        return handoff.job_id
    run_id = result.get("run_id")
    return run_id if isinstance(run_id, str) and to_agent.RUN_ID.fullmatch(run_id) else None


async def _recorded(app: Any, handoff: Handoff) -> list:
    """An AI employee's app results on that run (for a drafted case), best-effort."""
    if handoff.callee_kind != "employee" or not handoff.job_id:
        return []
    try:
        job = await employee_feedback.read_job(
            app, handoff.callee_project_id, handoff.owner_id, handoff.job_id
        )
    except Exception as exc:  # noqa: BLE001 - the item stands without them
        log.info("a sent-back run's steps couldn't be read: %s", type(exc).__name__)
        return []
    return list((job or {}).get("recorded") or [])


async def record_send_back(app: Any, db: Any, handoff: Handoff, what_to_fix: str) -> str | None:
    """Add the feedback item for `handoff` (the hand-off whose answer was sent back) and start
    sorting it. Returns its id, or None when the hand-off already has one (or the member's
    inbox is full, or its contents can't be sealed). Commits `db`."""
    settings = app.state.settings
    owner_id = await db.scalar(
        select(Project.owner_id).where(Project.id == handoff.callee_project_id)
    )
    if owner_id != handoff.owner_id:
        # Someone else's run of a shared lead: their request and the member's answer are
        # theirs, and the "what to fix" is the lead's own words about them, so nothing lands
        # in the member owner's inbox. (A "user" item is only ever the person's own comment.)
        return None
    if await db.scalar(select(FeedbackItem.id).where(FeedbackItem.handoff_id == handoff.id)):
        return None
    result = (jobs.unseal(handoff.result_json, settings) or {}) if handoff.result_json else {}
    run_id = _run_id(handoff, result)
    if run_id is None:
        return None
    given = jobs.unseal(handoff.input_json, settings) or {}
    content: dict[str, Any] = {
        "correction": what_to_fix,
        "input": str(given.get("request") or ""),
        "output": str(result.get("text") or ""),
        "history": [],
        "userId": None,
    }
    recorded = await _recorded(app, handoff)
    if recorded:
        content["recorded"] = recorded
    try:
        sealed = store.seal_content(content, settings)
    except ConnectionsError:
        return None
    project = await db.get(Project, handoff.callee_project_id)
    if project is None:
        return None
    await db.refresh(project, with_for_update=True)  # one writer at a time: the cap holds
    if await db.scalar(select(FeedbackItem.id).where(FeedbackItem.handoff_id == handoff.id)):
        await db.rollback()
        return None
    if not await store.make_room(db, project.id):
        await db.rollback()
        log.info("a send-back wasn't recorded: the member's feedback inbox is full")
        return None
    item = FeedbackItem(
        project_id=project.id,
        owner_id=handoff.owner_id,
        source=SOURCE,
        origin=SOURCE,
        run_id=run_id,
        rating="down",
        content_ciphertext=sealed,
        handoff_id=handoff.id,
    )
    db.add(item)
    try:
        await db.flush()
    except IntegrityError:  # another step recorded it first
        await db.rollback()
        return None
    item_id = item.id
    await db.commit()
    # Started in a clean context: this runs inside the ask tool's step.
    contextvars.Context().run(sorter.start, app, item_id)
    return item_id
