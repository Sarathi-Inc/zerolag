"""Feedback items: sealed contents, the item JSON, the per-agent cap. No commits here."""

import logging
from typing import Any

import httpx
from sqlalchemy import case, delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.assistant.runtime import seal, unseal
from zerolag.connections.crypto import ConnectionsError
from zerolag.feedback.models import STATUS_TEXT, FeedbackItem
from zerolag.runtime import activity, agents
from zerolag.runtime.target import RuntimeUnavailable
from zerolag.versions import cases as saved

log = logging.getLogger(__name__)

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


# --- status changes and the write-back to the agent --------------------------------------------

NOTE_MAX = 500  # the package's cap on a status note


def set_status(item: FeedbackItem, status: str, note: str | None = None) -> None:
    """Change an item's status (the caller commits, then calls `write_back` for a caller item).
    The change is sent to the agent now, or by the next sync if that fails."""
    item.status, item.status_note = status, note


def is_pending(item: FeedbackItem) -> bool:
    """A caller item whose status the agent has not been told yet."""
    return item.source == "caller" and (item.pushed_status or "received") != item.status


async def push_status(app: Any, src: Any, item: FeedbackItem) -> bool:
    """PUT one caller item's status to the agent; True (and `pushed_status` set) when the agent
    took it, or no longer has the item. Never raises; the caller commits."""
    if not item.agent_feedback_id:
        return False
    body = {"status": item.status, "note": (item.status_note or "")[:NOTE_MAX] or None}
    try:
        r = await agents.call_agent(
            app,
            src.container,
            src.key,
            "PUT",
            f"/v1/feedback/{item.agent_feedback_id}/status",
            body,
        )
    except (httpx.HTTPError, RuntimeUnavailable) as e:
        log.warning("couldn't write a feedback status to %s: %r", src.container, e)
        return False
    if r.status_code in (204, 404):  # 404: the agent dropped it; nothing to keep in step
        item.pushed_status = item.status
        return True
    log.warning("agent %s refused a feedback status (%s)", src.container, r.status_code)
    return False


async def write_back(app: Any, item_id: str) -> bool:
    """Write a committed caller item's status to its deployed agent, in its own session. False
    when it was not sent (no running agent, or the agent failed): the next sync retries."""
    async with app.state.sessionmaker() as db:
        item = await db.get(FeedbackItem, item_id)
        if item is None or not is_pending(item):
            return item is not None
        project_id = item.project_id
        await db.commit()  # no connection held while the agent answers
    src = await activity._deployed(app, project_id)
    if src is None:
        return False
    async with app.state.sessionmaker() as db:
        item = await db.get(FeedbackItem, item_id)
        if item is None:
            return True
        ok = await push_status(app, src, item)
        await db.commit()
        return ok
