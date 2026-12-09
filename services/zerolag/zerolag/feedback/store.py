"""Feedback items: sealed contents, the item JSON, the per-agent cap. No commits here."""

from typing import Any

from sqlalchemy import case, delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.assistant.runtime import seal, unseal
from zerolag.connections.crypto import ConnectionsError
from zerolag.feedback.models import STATUS_TEXT, FeedbackItem
from zerolag.versions import cases as saved

MAX_ITEMS = 1000
OVER_CAP = f"This agent has {MAX_ITEMS} feedback items waiting. Dismiss some first."
# Deleted first when the agent is at the cap, in this order, oldest first within a status.
TRIM_ORDER = ("dismissed", "duplicate", "preference")


def seal_content(content: dict[str, Any], settings: Any) -> str:
    """Seal an item's contents (or a draft case); ConnectionsError with a plain sentence."""
    try:
        return seal(content, settings)
    except ConnectionsError:
        raise ConnectionsError(saved.NO_KEY) from None


def open_sealed(text: str, settings: Any) -> Any:
    try:
        return unseal(text, settings)
    except ConnectionsError as e:
        raise ConnectionsError(
            saved.NO_KEY if "SECRET_KEY" in str(e) else saved.UNREADABLE
        ) from None
    except ValueError:
        raise ConnectionsError(saved.UNREADABLE) from None


def content_of(item: FeedbackItem, settings: Any) -> dict[str, Any]:
    data = open_sealed(item.content_ciphertext, settings)
    return data if isinstance(data, dict) else {}


def draft_of(item: FeedbackItem, settings: Any) -> dict[str, Any] | None:
    if item.draft_ciphertext is None:
        return None
    data = open_sealed(item.draft_ciphertext, settings)
    return data if isinstance(data, dict) else None


def _iso(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


def item_json(item: FeedbackItem, settings: Any) -> dict[str, Any]:
    content = content_of(item, settings)
    return {
        "id": item.id,
        "source": item.source,
        "runId": item.run_id,
        "rating": item.rating,
        "correction": content.get("correction"),
        "input": content.get("input"),
        "output": content.get("output"),
        "history": content.get("history") or [],
        "userId": content.get("userId"),
        "label": item.label,
        "labelReason": item.label_reason,
        "duplicateOf": item.duplicate_of,
        "status": item.status,
        "statusText": STATUS_TEXT[item.status],
        "statusNote": item.status_note,
        "draft": draft_of(item, settings),
        "caseId": item.case_id,
        "createdAt": _iso(item.created_at),
        "updatedAt": _iso(item.updated_at),
    }


async def count(db: AsyncSession, project_id: str) -> int:
    return (await db.scalar(select(func.count()).where(FeedbackItem.project_id == project_id))) or 0


async def make_room(db: AsyncSession, project_id: str) -> bool:
    """Delete the oldest dismissed, then duplicate, then preference items until one more fits.
    False (nothing deleted beyond what helped) when none are left and the agent is still full."""
    over = await count(db, project_id) - (MAX_ITEMS - 1)
    if over <= 0:
        return True
    rank = case(*[(FeedbackItem.status == s, i) for i, s in enumerate(TRIM_ORDER)], else_=99)
    ids = list(
        await db.scalars(
            select(FeedbackItem.id)
            .where(FeedbackItem.project_id == project_id, FeedbackItem.status.in_(TRIM_ORDER))
            .order_by(rank, FeedbackItem.created_at, FeedbackItem.id)
            .limit(over)
        )
    )
    if ids:
        await db.execute(delete(FeedbackItem).where(FeedbackItem.id.in_(ids)))
        await db.flush()
    return len(ids) >= over


async def owner_item(db: AsyncSession, project_id: str, run_id: str) -> FeedbackItem | None:
    return await db.scalar(
        select(FeedbackItem)
        .where(
            FeedbackItem.project_id == project_id,
            FeedbackItem.source == "owner",
            FeedbackItem.run_id == run_id,
        )
        .order_by(FeedbackItem.created_at, FeedbackItem.id)
        .limit(1)
    )


async def recent(db: AsyncSession, project_id: str, exclude_id: str) -> list[FeedbackItem]:
    rows = await db.scalars(
        select(FeedbackItem)
        .where(FeedbackItem.project_id == project_id, FeedbackItem.id != exclude_id)
        .order_by(FeedbackItem.created_at.desc(), FeedbackItem.id.desc())
        .limit(20)
    )
    return list(rows)
