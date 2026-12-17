"""Feedback from deployed agents: read it into Zerolag's inbox and write statuses back.

Every five minutes each running chat or io agent is asked for `GET /v1/feedback` (the key
holder's feed, every user's ratings). What an agent sends is data, never trusted: each item is
checked and cut, and one that echoes the agent's key is skipped.

- The cursor is the agent's `<UTC time>|<id>` of the last item read. A late commit in the agent
  could land before it, so each read starts `OVERLAP` before the stored cursor and items are
  upserted by the agent's feedback id; a re-read changes nothing.
- A new thumbs-down, or a rating changed from up to down, is sorted. A changed rating or
  correction updates the item and keeps its case and draft.
- Zerolag's own status write-backs make an item reappear once in the feed; it is the same rating,
  so nothing changes.
- Statuses changed since the last successful push are sent again (`store.push_item`).
"""

import logging
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import quote

import httpx
from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.assistant import runtime as jobs
from zerolag.builder.models import Project
from zerolag.connections.crypto import ConnectionsError
from zerolag.feedback import sorter, store
from zerolag.feedback.models import STATUSES, FeedbackItem, FeedbackSync
from zerolag.generate.runner import _cap_message
from zerolag.runtime import activity, agents
from zerolag.runtime.models import AgentRuntime
from zerolag.runtime.target import RuntimeUnavailable
from zerolag.versions import cases as saved

log = logging.getLogger(__name__)

TICK = "feedback_sync"
EVERY_FIVE_MINUTES = "*/5 * * * *"
PAGE_LIMIT = 100
MAX_PAGES = 5  # a tick reads at most this many pages from one agent
OVERLAP = timedelta(seconds=10)
PUSH_BATCH = 100
FIELD_MAX = 64 * 1024  # bytes per text field of one item
HISTORY_MAX = 40
HISTORY_FIELD_MAX = 4 * 1024
ID_MAX = 200
NO_PREFERENCE = "Only a user of a chat agent with memory can have a preference saved."
NOT_RUNNING = "Deploy the agent to save a preference."
UNREACHABLE = "The agent couldn't be reached."
KEY_REFUSED = "The agent refused Zerolag's key, so the preference wasn't saved."
RETRY_SORTS = 10  # unlabelled thumbs-down items re-sorted per project per tick


def _stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _cursor_of(raw: dict[str, Any]) -> str | None:
    """The package's cursor for an item: its update time in UTC with a Z, then its id."""
    try:
        return f"{_stamp(datetime.fromisoformat(raw['updatedAt']))}|{raw['id']}"
    except (KeyError, TypeError, ValueError):
        return None


def _since(cursor: str | None) -> str | None:
    """Where this tick starts reading: `OVERLAP` before the stored cursor, from the smallest id."""
    if not cursor:
        return None
    try:
        at = datetime.fromisoformat(cursor.partition("|")[0])
    except ValueError:
        return None
    return f"{_stamp(at - OVERLAP)}|0"


def _short(value: Any, limit: int = FIELD_MAX) -> str | None:
    return activity._cut(value, limit)[0] if isinstance(value, str) else None


def _history(raw: Any) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for m in raw if isinstance(raw, list) else []:
        if (
            isinstance(m, dict)
            and m.get("role") in ("user", "assistant")
            and isinstance(m.get("content"), str)
        ):
            out.append(
                {"role": m["role"], "content": activity._cut(m["content"], HISTORY_FIELD_MAX)[0]}
            )
    return out[-HISTORY_MAX:]


def _clean(raw: Any, src: Any) -> dict[str, Any] | None:
    """One feed item in Zerolag's shape, or None when it is unusable."""
    if not isinstance(raw, dict):
        return None
    fid, run_id, rating = raw.get("id"), raw.get("runId"), raw.get("rating")
    if not isinstance(fid, str) or not 0 < len(fid) <= ID_MAX:
        return None
    if not isinstance(run_id, str) or not 0 < len(run_id) <= ID_MAX or rating not in ("up", "down"):
        return None
    run = raw.get("run") if isinstance(raw.get("run"), dict) else {}
    user = raw.get("userId")
    content = {
        "correction": _short(raw.get("correction"), 2000) or None,
        "input": _short(run.get("input")),
        "output": _short(run.get("output")),
        "history": _history(raw.get("history")),
        "userId": user if isinstance(user, str) and 0 < len(user) <= ID_MAX else None,
    }
    if activity._leaks(src, content):
        log.warning("an agent echoed its key in feedback; item skipped")
        return None
    status = raw.get("status")
    return {
        "id": fid,
        "runId": run_id,
        "rating": rating,
        "content": content,
        "status": status if status in STATUSES else "received",
    }


async def _upsert(
    db: AsyncSession, settings: Any, project: Project, found: dict[str, Any]
) -> tuple[bool, bool]:
    """(changed, sort). Creates the item or applies a changed rating or correction."""
    item = await db.scalar(
        select(FeedbackItem).where(
            FeedbackItem.project_id == project.id,
            FeedbackItem.agent_feedback_id == found["id"],
        )
    )
    sealed = store.seal_content(found["content"], settings)
    feed_status = found["status"]
    if item is None:
        await db.refresh(project, with_for_update=True)  # one writer at a time: the cap holds
        if not await store.make_room(db, project.id):
            log.info("project %s is full of feedback; item %s skipped", project.id, found["id"])
            return False, False
        db.add(
            FeedbackItem(
                project_id=project.id,
                owner_id=project.owner_id,
                source="caller",
                agent_feedback_id=found["id"],
                run_id=found["runId"],
                rating=found["rating"],
                content_ciphertext=sealed,
                # Re-imported after a cap trim: it keeps the status the agent holds, unsorted.
                status=feed_status,
                pushed_status=None if feed_status == "received" else feed_status,
            )
        )
        await db.flush()
        return True, found["rating"] == "down" and feed_status == "received"
    try:
        old = store.content_of(item, settings)
    except ConnectionsError:
        old = {}
    # What the agent holds now, so the next push re-sends a status it reset by a re-rating.
    item.pushed_status = None if feed_status == "received" else feed_status
    rating_changed = item.rating != found["rating"]
    correction_changed = old.get("correction") != found["content"]["correction"]
    if not rating_changed and not correction_changed:
        await db.flush()
        return False, False  # a re-read, or our own status write coming back
    was_up = item.rating == "up"
    item.rating, item.content_ciphertext = found["rating"], sealed  # the case and draft stay
    resort = found["rating"] == "down" and item.case_id is None
    if resort and (was_up or correction_changed):
        store.reset_unsorted(item)  # sorted afresh, whatever the owner did before
    else:
        resort = False
    await db.flush()
    return True, resort


async def _read_feed(app: Any, src: Any, cursor: str | None) -> list[dict[str, Any]] | None:
    """Up to `MAX_PAGES` pages of the feed after `cursor`; None when the agent has no feedback
    (an older template)."""
    items: list[dict[str, Any]] = []
    since = _since(cursor)
    for _ in range(MAX_PAGES):
        params = {"limit": str(PAGE_LIMIT), **({"since": since} if since else {})}
        status, data = await activity._read(app, src, "/v1/feedback", params)
        if status == 404:
            return None
        if status != 200 or not isinstance(data, dict) or not isinstance(data.get("items"), list):
            log.warning("an agent sent an unreadable feedback page (%s)", status)
            raise activity._Unreadable
        items.extend(data["items"][:PAGE_LIMIT])
        nxt = data.get("next")
        if not isinstance(nxt, str) or not nxt:
            break
        since = nxt
    return items


async def _push_pending(app: Any, src: Any, project_id: str) -> None:
    async with app.state.sessionmaker() as db:
        ids = list(
            await db.scalars(
                select(FeedbackItem.id)
                .where(
                    FeedbackItem.project_id == project_id,
                    FeedbackItem.source == "caller",
                    FeedbackItem.agent_feedback_id.is_not(None),
                    FeedbackItem.status != func.coalesce(FeedbackItem.pushed_status, "received"),
                )
                .order_by(FeedbackItem.updated_at)
                .limit(PUSH_BATCH)
            )
        )
        await db.commit()  # no connection held while the agent answers
    for item_id in ids:
        await store.push_item(app, src, item_id)


async def sync_project(app: Any, project_id: str) -> int:
    """Read one deployed chat or io agent's new feedback and push pending statuses. Returns the
    items created or changed. 0 for an agent that isn't deployed and running, isn't a chat or io
    agent, or has no feedback endpoint."""
    settings = app.state.settings
    async with app.state.sessionmaker() as db:
        project = await db.get(Project, project_id)
        if project is None:
            return 0
        if (await saved.plan_data(db, project_id)).get("template") not in saved.AGENT_TEMPLATES:
            return 0
        row = await db.get(FeedbackSync, project_id)
        cursor = row.cursor if row else None
        await db.commit()  # no connection held while the agent answers
    src = await activity.deployed_source(app, project_id)
    if src is None:
        return 0
    feed = await _read_feed(app, src, cursor)
    if feed is None:
        log.info("agent of %s has no feedback endpoint yet; skipped", project_id)
        return 0
    changed, to_sort, new_cursor = 0, [], cursor
    async with app.state.sessionmaker() as db:
        project = await db.get(Project, project_id)
        if project is None:
            return 0
        for raw in feed:
            found = _clean(raw, src)
            if found is None:
                continue
            try:
                async with db.begin_nested():
                    did, sort = await _upsert(db, settings, project, found)
            except ConnectionsError as e:
                log.warning("feedback of %s not stored: %s", project_id, e)
                return changed  # no key: nothing can be sealed; the cursor stays
            changed += did
            if sort:
                to_sort.append(found["id"])
            new_cursor = _cursor_of(raw) or new_cursor
        sync = await db.get(FeedbackSync, project_id)
        if sync is None:
            sync = FeedbackSync(project_id=project_id)
            db.add(sync)
        if cursor and (not new_cursor or new_cursor < cursor):
            new_cursor = cursor  # never backwards
        sync.cursor, sync.synced_at = new_cursor, datetime.now(UTC)
        await db.flush()
        ids = list(
            await db.scalars(
                select(FeedbackItem.id).where(
                    FeedbackItem.project_id == project_id,
                    FeedbackItem.agent_feedback_id.in_(to_sort),
                )
            )
        )
        await db.commit()
    for item_id in ids:
        sorter.start(app, item_id)
    await _retry_unsorted(app, project_id, set(ids))
    await _push_pending(app, src, project_id)
    return changed


async def _retry_unsorted(app: Any, project_id: str, started: set[str]) -> None:
    """Sort again up to `RETRY_SORTS` thumbs-down items the sorter never labelled (it was
    unreachable or the owner was at the cap), unless the owner is at the daily cap now."""
    async with app.state.sessionmaker() as db:
        owner_id = await db.scalar(select(Project.owner_id).where(Project.id == project_id))
        ids = list(
            await db.scalars(
                select(FeedbackItem.id)
                .where(
                    FeedbackItem.project_id == project_id,
                    FeedbackItem.rating == "down",
                    FeedbackItem.label == "unlabelled",
                    FeedbackItem.status == "received",
                    FeedbackItem.case_id.is_(None),
                )
                .order_by(FeedbackItem.created_at, FeedbackItem.id)
                .limit(RETRY_SORTS)
            )
        )
        await db.commit()
    ids = [i for i in ids if i not in started and not sorter.is_sorting(i)]
    if not ids or owner_id is None or await _cap_message(app, owner_id) is not None:
        return
    for item_id in ids:
        sorter.start(app, item_id)


async def run_sync(app: Any, now: datetime) -> None:
    """The tick: every project with a deployment is synced on its own."""
    try:
        async with app.state.sessionmaker() as db:
            project_ids = list(
                await db.scalars(
                    select(AgentRuntime.project_id).where(
                        AgentRuntime.deployed_status.notin_(("none", "stopped")),
                        AgentRuntime.agent_key_hash.is_not(None),
                    )
                )
            )
            await db.commit()
    except Exception:
        log.exception("feedback sync could not list agents")
        return
    for pid in project_ids:
        try:
            n = await sync_project(app, pid)
            if n:
                log.info("feedback sync took %d items from %s", n, pid)
        except activity._Unreadable:
            log.warning("feedback of %s couldn't be read; skipped", pid)
        except Exception:
            log.exception("feedback sync failed for %s", pid)
    await _retry_elsewhere(app, set(project_ids))


async def _retry_elsewhere(app: Any, synced: set[str]) -> None:
    """Sort again the unlabelled thumbs-down items of projects the sync didn't visit: AI
    employees (never deployed) and agents rated from Test before they were deployed."""
    try:
        async with app.state.sessionmaker() as db:
            pending = set(
                await db.scalars(
                    select(FeedbackItem.project_id)
                    .where(
                        FeedbackItem.rating == "down",
                        FeedbackItem.label == "unlabelled",
                        FeedbackItem.status == "received",
                        FeedbackItem.case_id.is_(None),
                    )
                    .distinct()
                )
            )
            await db.commit()
    except Exception:
        log.exception("feedback sync could not list unsorted items")
        return
    for pid in sorted(pending - synced):
        try:
            await _retry_unsorted(app, pid, set())
        except Exception:
            log.exception("feedback retry failed for %s", pid)


jobs.register_tick(TICK, EVERY_FIVE_MINUTES, run_sync)


async def save_preference(app: Any, db: AsyncSession, item: FeedbackItem) -> None:
    """POST an item's correction (else its label reason) to the user's memory in the agent.
    HTTPException 409 for anything that can't be saved; 502 when the agent can't be reached."""
    settings = app.state.settings
    plan = await saved.plan_data(db, item.project_id)
    if item.source != "caller" or plan.get("template") != "chat" or not plan.get("memory"):
        raise HTTPException(status_code=409, detail=NO_PREFERENCE)
    try:
        content = store.content_of(item, settings)
    except ConnectionsError as e:
        raise HTTPException(status_code=409, detail=str(e)) from None
    if content.get("gone"):
        raise HTTPException(status_code=409, detail=store.GONE)
    user = content.get("userId")
    text = (content.get("correction") or item.label_reason or "").strip()
    if not isinstance(user, str) or not user or not text:
        raise HTTPException(status_code=409, detail=NO_PREFERENCE)
    project_id, item_id = item.project_id, item.id
    fid, status, note = item.agent_feedback_id, item.status, item.status_note
    await db.commit()  # no connection held while the agent answers
    src = await activity.deployed_source(app, project_id)
    if src is None:
        raise HTTPException(status_code=409, detail=NOT_RUNNING)
    try:
        # The user may have deleted their data since the item was read: ask the agent first.
        held = await agents.call_agent(
            app,
            src.container,
            src.key,
            "PUT",
            f"/v1/feedback/{fid}/status",
            {"status": status, "note": store.outgoing_note(note)},
        )
    except (httpx.HTTPError, RuntimeUnavailable):
        raise HTTPException(status_code=502, detail=UNREACHABLE) from None
    if held.status_code == 404:
        await store.mark_gone(app, item_id)
        raise HTTPException(status_code=409, detail=store.GONE)
    if held.status_code in (401, 403):
        raise HTTPException(status_code=502, detail=KEY_REFUSED)
    if held.status_code != 204:
        raise HTTPException(status_code=502, detail=UNREACHABLE)
    try:
        r = await agents.call_agent(
            app,
            src.container,
            src.key,
            "POST",
            f"/v1/users/{quote(user, safe='')}/memory",
            {"text": text},
        )
    except (httpx.HTTPError, RuntimeUnavailable):
        raise HTTPException(status_code=502, detail=UNREACHABLE) from None
    if r.status_code == 201:
        return
    if r.status_code in (401, 403):
        raise HTTPException(status_code=502, detail=KEY_REFUSED)
    if 400 <= r.status_code < 500:
        raise HTTPException(status_code=409, detail=NO_PREFERENCE)
    raise HTTPException(status_code=502, detail=UNREACHABLE)
