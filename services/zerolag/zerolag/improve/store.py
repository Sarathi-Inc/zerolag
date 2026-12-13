"""Reads and writes around an improvement: linked feedback, item status moves, closing stale
proposals. No commits here."""

import difflib
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.feedback import store as feedback_store
from zerolag.feedback.models import FeedbackItem
from zerolag.improve.models import Improvement
from zerolag.versions.models import AgentChange, AgentVersion


async def linked_feedback(
    db: AsyncSession, project_id: str, case_ids: list[str]
) -> dict[str, list[FeedbackItem]]:
    """The `case_added` feedback items made into each of these cases, oldest first."""
    out: dict[str, list[FeedbackItem]] = {cid: [] for cid in case_ids}
    if not case_ids:
        return out
    rows = await db.scalars(
        select(FeedbackItem)
        .where(
            FeedbackItem.project_id == project_id,
            FeedbackItem.case_id.in_(case_ids),
            FeedbackItem.status == "case_added",
        )
        .order_by(FeedbackItem.created_at, FeedbackItem.id)
    )
    for item in rows:
        out[item.case_id or ""].append(item)
    return out


async def next_version_number(db: AsyncSession, project_id: str) -> int:
    """The number the next version of the agent would get."""
    top = await db.scalar(
        select(func.max(AgentVersion.number)).where(AgentVersion.project_id == project_id)
    )
    return (top or 0) + 1


async def mark_proposed(db: AsyncSession, item_ids: list[str], number: int) -> None:
    """The items are in a proposed version `number` (the caller commits; the sync pushes the
    status to the agent)."""
    if not item_ids:
        return
    for item in await db.scalars(select(FeedbackItem).where(FeedbackItem.id.in_(item_ids))):
        feedback_store.set_status(item, "proposed")
        item.version_number = number


async def return_to_inbox(
    db: AsyncSession, item_ids: list[str], note: str | None = None
) -> list[str]:
    """The items still `proposed` go back to `case_added` with no version, with `note` (the
    caller commits; the sync pushes the status to the agent). An item the owner moved meanwhile
    (dismissed, say) keeps its status. Returns the ids moved."""
    if not item_ids:
        return []
    moved = []
    for item in await db.scalars(
        select(FeedbackItem).where(FeedbackItem.id.in_(item_ids), FeedbackItem.status == "proposed")
    ):
        feedback_store.set_status(item, "case_added", note)
        item.version_number = None
        moved.append(item.id)
    return moved


async def mark_live(db: AsyncSession, item_ids: list[str], number: int) -> list[str]:
    """The proposed items are live in version `number` (the caller commits; the sync pushes the
    status to the agent). An item that left `proposed` meanwhile keeps its status. Returns the
    ids moved."""
    if not item_ids:
        return []
    moved = []
    for item in await db.scalars(
        select(FeedbackItem).where(FeedbackItem.id.in_(item_ids), FeedbackItem.status == "proposed")
    ):
        feedback_store.set_status(item, "live")
        item.version_number = number
        moved.append(item.id)
    return moved


async def close(db: AsyncSession, row: Improvement, reason: str) -> list[str]:
    """Discard one proposal with `reason`; its proposed items go back to the inbox with the
    note "Proposal closed: <reason>". Returns the ids moved (the caller commits)."""
    moved = await return_to_inbox(
        db, [str(i) for i in row.feedback_ids or []], note=f"Proposal closed: {reason}"
    )
    row.status, row.stage, row.discard_reason = "discarded", None, reason
    row.finished_at = row.finished_at or datetime.now(UTC)
    return moved


async def close_stale(db: AsyncSession, project_id: str, reason: str) -> list[str]:
    """The agent changed: cancel its running improvement, then discard every proposal still
    running or waiting for review, its items back in the inbox. Returns the item ids moved
    (the caller commits, then may write them back).

    The run is cancelled first, before this session reads or writes any improvement row: the
    cancelled run records itself as interrupted in its own session, and a row this session
    had already written (and so locked) would make the two wait on each other. Never call it
    from inside the improvement run (a candidate build's finish)."""
    from zerolag.improve import run as improve_run  # the run imports the build, which calls us

    await improve_run.cancel(project_id)
    rows = await db.scalars(
        select(Improvement)
        .where(
            Improvement.project_id == project_id,
            Improvement.status.in_(("running", "review")),
        )
        .execution_options(populate_existing=True)  # what the cancelled run just wrote
    )
    moved: list[str] = []
    for row in list(rows):
        moved += await close(db, row, reason)
    return moved


def diff(old: str, new: str | None) -> list[dict[str, str]]:
    """The learned rules' change, line by line: {"op": " " | "+" | "-", "text"}."""
    if new is None:
        return []
    out = []
    for line in difflib.ndiff(old.splitlines(), new.splitlines()):
        if line.startswith("? "):
            continue
        out.append({"op": line[0], "text": line[2:]})
    return out


def _iso(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


async def approved_details(db: AsyncSession, project_id: str) -> dict[int, dict[str, Any]]:
    """The approved improvement behind each `improve` version, by version number."""
    rows = await db.scalars(
        select(Improvement).where(
            Improvement.project_id == project_id,
            Improvement.status == "approved",
            Improvement.version_number.is_not(None),
        )
    )
    return {
        row.version_number: {
            "id": row.id,
            "feedbackCount": len(row.feedback_ids or []),
            "livePassed": row.live_passed,
            "liveTotal": row.live_total,
            "candidatePassed": row.candidate_passed,
            "candidateTotal": row.candidate_total,
            "approvedAt": _iso(row.approved_at),
            "diff": diff(row.old_rules or "", row.new_rules),
            "trigger": row.trigger,
        }
        for row in rows
        if row.version_number is not None
    }


async def lineage(db: AsyncSession, project_id: str, target: int) -> set[int]:
    """Version `target` and every version it was built on. Each new version is built on the
    version current when it was made (an improvement on its base, a plan or template build on
    the live version's learned rules; neither can start during a revert), so replaying the
    Changes list's `version` and `revert` entries in order gives each version's parent."""
    parent: dict[int, int | None] = {}
    current: int | None = None
    for kind, number in (
        await db.execute(
            select(AgentChange.kind, AgentChange.version_number)
            .where(
                AgentChange.project_id == project_id,
                AgentChange.kind.in_(("version", "revert")),
                AgentChange.version_number.is_not(None),
            )
            .order_by(AgentChange.created_at, AgentChange.version_number)
        )
    ).all():
        if kind == "version":
            parent[number] = current
        current = number
    line: set[int] = set()
    n: int | None = target
    while n is not None and n not in line:
        line.add(n)
        n = parent.get(n)
    return line


async def mark_reverted(db: AsyncSession, project_id: str, target: int) -> list[str]:
    """Reverting to version `target` undoes every version outside its lineage: their live
    items read "Reverted in vN", keeping their number. Items of `target` and of the versions
    it was built on are live again, since its rules hold theirs: going back to v3 after a
    revert to v1 brings back v2's items too, but not those of a v4 made on v1 (the caller
    commits). Returns the ids moved."""
    line = await lineage(db, project_id, target)
    moved = []
    for item in await db.scalars(
        select(FeedbackItem).where(
            FeedbackItem.project_id == project_id,
            FeedbackItem.status.in_(("live", "reverted")),
            FeedbackItem.version_number.is_not(None),
        )
    ):
        want = "live" if item.version_number in line else "reverted"
        if item.status != want:
            feedback_store.set_status(item, want)
            moved.append(item.id)
    return moved
