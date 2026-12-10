"""Reads and writes around an improvement: linked feedback, item status moves. No commits here."""

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.feedback import store as feedback_store
from zerolag.feedback.models import FeedbackItem
from zerolag.versions.models import AgentVersion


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


async def return_to_inbox(db: AsyncSession, item_ids: list[str], note: str | None = None) -> None:
    """The items go back to `case_added` with no version, with `note` (the caller commits; the
    sync pushes the status to the agent)."""
    if not item_ids:
        return
    for item in await db.scalars(select(FeedbackItem).where(FeedbackItem.id.in_(item_ids))):
        feedback_store.set_status(item, "case_added", note)
        item.version_number = None


async def mark_live(db: AsyncSession, item_ids: list[str], number: int) -> None:
    """The proposed items are live in version `number` (the caller commits; the sync pushes the
    status to the agent). An item that left `proposed` meanwhile keeps its status."""
    if not item_ids:
        return
    for item in await db.scalars(
        select(FeedbackItem).where(FeedbackItem.id.in_(item_ids), FeedbackItem.status == "proposed")
    ):
        feedback_store.set_status(item, "live")
        item.version_number = number
