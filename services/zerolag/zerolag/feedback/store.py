"""Feedback items: sealed contents, the item JSON, the per-agent cap. No commits here."""

import asyncio
import logging
import weakref
from typing import Any

import httpx
from sqlalchemy import case, delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.assistant.runtime import seal, unseal
from zerolag.connections.crypto import ConnectionsError
from zerolag.feedback.models import STATUS_TEXT, FeedbackItem
from zerolag.proxy.limits import is_limit_refusal
from zerolag.runtime import activity, agents
from zerolag.runtime.target import RuntimeUnavailable
from zerolag.versions import cases as saved
from zerolag.versions import store as versions_store

log = logging.getLogger(__name__)

MAX_ITEMS = 1000
OVER_CAP = f"This agent has {MAX_ITEMS} feedback items waiting. Dismiss some first."
# Deleted first when the agent is at the cap, in this order, oldest first within a status.
GONE = "This user's feedback was deleted from the agent."
GONE_NOTE = "Deleted from the agent."
# Proposed, live and reverted items are never deleted.
TRIM_ORDER = ("dismissed", "duplicate", "preference")


# The owner's "Add as test" (and drift, which adds the owner's own corrections the same way).
ADDED_SUMMARY = "Added a saved test case from feedback."


async def add_as_test(
    db: AsyncSession,
    settings: Any,
    project: Any,
    item: FeedbackItem,
    draft: dict[str, Any],
    pool: str | None = None,
    actor: str = "owner",
    actor_id: str | None = None,
) -> Any:
    """Make `draft` (the item's checked case) a saved case of the agent, linked to the item
    (`case_added`); returns the case. `actor` is who added it ("collaborator" for one of the
    agent's collaborators, "editor" for a co-editor). Raises `CaseRefused` or
    `ConnectionsError`. The caller commits."""
    # A collaborator's (or a personal token's) accepted case is theirs (`autonomy.decide`
    # asks about it); a co-editor's is trusted like the owner's.
    source = actor if actor in ("collaborator", "token") else "feedback"
    row = await versions_store.add_saved_case(
        db, settings, project, project.owner_id, source, draft, ADDED_SUMMARY, pool, actor, actor_id
    )
    item.case_id = row.id
    set_status(item, "case_added")
    return row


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


def private_run(item: FeedbackItem) -> bool:
    """The rated run is someone's own, kept from everyone else: a "user" item, or a co-editor's
    rating of their own AI employee run (`rater_ciphertext`). Its content is only the comment
    and the step: nothing to replay, no case drafted or made from it."""
    return item.source == "user" or item.rater_ciphertext is not None


def draft_of(item: FeedbackItem, settings: Any) -> dict[str, Any] | None:
    if item.draft_ciphertext is None:
        return None
    data = open_sealed(item.draft_ciphertext, settings)
    return data if isinstance(data, dict) else None


def _iso(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


VERSIONED_TEXT = {
    "proposed": "In v{n} (proposed)",
    "live": "Live in v{n}",
    "reverted": "Reverted in v{n}",
}


def status_text(item: FeedbackItem) -> str:
    """The status as people read it: with its version when it has one ("Live in v6")."""
    template = VERSIONED_TEXT.get(item.status)
    if template is not None and item.version_number is not None:
        return template.format(n=item.version_number)
    return STATUS_TEXT[item.status]


# Shown with a "user" item in the owner's inbox; `USER_NOTE_SHARED` to anyone else working on it.
USER_NOTE = "From someone using your shared AI employee. Their messages and app data stay private."
USER_NOTE_SHARED = (
    "From someone using this shared AI employee. Their messages and app data stay private."
)


def item_json(
    item: FeedbackItem,
    settings: Any,
    whole: bool = True,
    owner: bool = True,
    viewer_id: str | None = None,
) -> dict[str, Any]:
    """The item for Studio. The user's id never leaves Zerolag; `hasUser` says there is one.
    A "user" item (someone using a shared AI employee) has no conversation: it carries the
    note and the step that went wrong instead, and never says who rated it. Not `whole` (a
    co-editor's view of a run they didn't rate, `whole_for`): only the correction and the
    step, never the run's input, answer, conversation, draft case, case, label reason or id.
    `owner`: shown to the agent's owner (a "user" item's note says "your"). `viewer_id`: who
    reads it: the co-editor who rated their own AI employee run reads the run whole."""
    content = content_of(item, settings)
    if item.rater_ciphertext is not None and viewer_id is not None and viewer_id == item.rater_id:
        rater = open_sealed(item.rater_ciphertext, settings)
        content = rater if isinstance(rater, dict) else content
    out = {
        "id": item.id,
        "source": item.source,
        "runId": item.run_id,
        "rating": item.rating,
        "correction": content.get("correction"),
        "input": content.get("input"),
        "output": content.get("output"),
        "history": content.get("history") or [],
        "hasUser": bool(content.get("userId")) and not content.get("gone"),
        "label": item.label,
        "labelReason": item.label_reason,
        "duplicateOf": item.duplicate_of,
        "status": item.status,
        "statusText": status_text(item),
        "statusNote": item.status_note,
        "draft": draft_of(item, settings),
        "caseId": item.case_id,
        "createdAt": _iso(item.created_at),
        "updatedAt": _iso(item.updated_at),
    }
    if item.source == "user":  # the run is theirs: never named to the owner
        note = USER_NOTE if owner else USER_NOTE_SHARED
        out |= {"runId": None, "note": note, "step": content.get("step")}
    if not whole:
        out |= {
            "runId": None,
            "input": None,
            "output": None,
            "history": [],
            "hasUser": False,
            "draft": None,
            "caseId": None,
            "labelReason": None,
            "step": content.get("step"),
        }
    return out


def whole_for(item: FeedbackItem, role: str, person_id: str) -> bool:
    """Whether someone working on the agent sees the item whole: the owner (and an outside
    collaborator, as before co-editors) always; a co-editor only an item they rated. A
    co-editor's own AI employee run is whole only for them (the owner reads its comment and
    step)."""
    if item.rater_ciphertext is not None:
        return item.rater_id == person_id
    return role != "editor" or item.rater_id == person_id


def raters_item_json(item: FeedbackItem, settings: Any) -> dict[str, Any]:
    """A "user" item as the person who gave it sees it: their rating, comment, the step and
    what became of it; never the owner's label, reason or notes."""
    content = content_of(item, settings)
    return {
        "id": item.id,
        "runId": item.run_id,
        "rating": item.rating,
        "correction": content.get("correction"),
        "step": content.get("step"),
        "status": item.status,
        "statusText": status_text(item),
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


async def owner_item(
    db: AsyncSession,
    project_id: str,
    run_id: str,
    source: str = "owner",
    rater_id: str | None = None,
) -> FeedbackItem | None:
    """The run's rating from Zerolag by `source` ("owner", "collaborator" for the agent's
    collaborators, or "editor" or "user" with `rater_id` for a co-editor or someone using a
    shared AI employee)."""
    return await db.scalar(
        select(FeedbackItem)
        .where(
            FeedbackItem.project_id == project_id,
            FeedbackItem.source == source,
            FeedbackItem.run_id == run_id,
            FeedbackItem.rater_id == rater_id
            if rater_id is not None
            else FeedbackItem.rater_id.is_(None),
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


def reset_unsorted(item: FeedbackItem) -> None:
    """Back to unlabelled and received, as a rating that changed no longer fits its label.
    The caller only does this when no case was made from the item."""
    item.label, item.label_reason, item.duplicate_of = "unlabelled", None, None
    item.status, item.status_note, item.draft_ciphertext = "received", None, None


def is_pending(item: FeedbackItem) -> bool:
    """A caller item whose status the agent has not been told yet."""
    return item.source == "caller" and (item.pushed_status or "received") != item.status


def outgoing_note(note: str | None) -> str | None:
    """A note as it may leave Zerolag for the agent (and its callers): cut to NOTE_MAX, and
    never a spending refusal, which can carry the admin's contact."""
    if not note or is_limit_refusal(note):
        return None
    return note[:NOTE_MAX] or None


def _pushed_note(item: FeedbackItem) -> str | None:
    """The note sent with a status: the version text ("Live in v6") for a status that has a
    version, otherwise the item's own note (never a spending refusal)."""
    if item.status in VERSIONED_TEXT and item.version_number is not None:
        return status_text(item)
    return outgoing_note(item.status_note)


_push_locks: "weakref.WeakValueDictionary[str, asyncio.Lock]" = weakref.WeakValueDictionary()


async def push_item(app: Any, src: Any, item_id: str) -> bool:
    """Send one caller item's current status to its agent. Pushes for one item run one at a
    time (a lock per item, in this process), and each reads the status afresh once it holds the
    lock, so the agent always ends with the newest one and `pushed_status` is what it holds.
    No connection is held while the agent answers. True when the agent took it, the item needs
    no push, or the agent no longer has it; False (the next sync retries) otherwise."""
    lock = _push_locks.get(item_id)
    if lock is None:
        lock = _push_locks[item_id] = asyncio.Lock()
    async with lock:
        async with app.state.sessionmaker() as db:
            item = await db.get(FeedbackItem, item_id)
            if item is None:
                return True
            if not item.agent_feedback_id or item.source != "caller":
                return True
            if not is_pending(item):
                return True
            try:
                if content_of(item, app.state.settings).get("gone"):
                    item.pushed_status = item.status  # erased: never pushed again
                    await db.commit()
                    return True
            except ConnectionsError:
                pass
            fid, status, note = item.agent_feedback_id, item.status, _pushed_note(item)
            await db.commit()
        body = {"status": status, "note": outgoing_note(note)}
        try:
            r = await agents.call_agent(
                app, src.container, src.key, "PUT", f"/v1/feedback/{fid}/status", body
            )
        except (httpx.HTTPError, RuntimeUnavailable) as e:
            log.warning("couldn't write a feedback status to an agent: %s", type(e).__name__)
            return False
        if r.status_code == 404:  # the agent no longer has it: its user deleted it
            await mark_gone(app, item_id)
            return True
        if r.status_code != 204:
            log.warning("an agent refused a feedback status (%s)", r.status_code)
            return False
        async with app.state.sessionmaker() as db:
            item = await db.get(FeedbackItem, item_id)
            if item is not None:
                item.pushed_status = status  # what the agent holds now
            await db.commit()
        return True


async def mark_gone(app: Any, item_id: str) -> None:
    """The agent no longer has this item (its user deleted their data): drop the user id from
    the sealed copy, note it, and never push it again. Zerolag keeps the rest of the sealed copy."""
    settings = app.state.settings
    async with app.state.sessionmaker() as db:
        item = await db.get(FeedbackItem, item_id)
        if item is None:
            return
        try:
            content = content_of(item, settings)
            content.pop("userId", None)
            content["gone"] = True
            item.content_ciphertext = seal_content(content, settings)
        except ConnectionsError:
            pass  # unreadable anyway; nothing to strip
        item.status_note = GONE_NOTE
        item.pushed_status = item.status
        await db.commit()


async def write_back(app: Any, item_id: str) -> bool:
    """Write a committed caller item's status to its deployed agent. False when it was not
    sent (no running agent, or the agent failed): the next sync retries."""
    async with app.state.sessionmaker() as db:
        item = await db.get(FeedbackItem, item_id)
        if item is None or not is_pending(item):
            return True
        project_id = item.project_id
        await db.commit()  # no connection held while the agent answers
    src = await activity.deployed_source(app, project_id)
    if src is None:
        return False
    return await push_item(app, src, item_id)
