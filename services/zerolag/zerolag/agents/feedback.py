"""Ratings on runs, in `native_feedback`: a caller rates a run it can read; the key holder
lists every user's feedback and writes back what became of it (its status).

Ported from the chat/io skeleton's app/feedback.py (the same file in both); every query is
in the agent's scope. A chat run's earlier conversation turns come from `history`; an io
agent's runs have none.
"""

import json
import secrets
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import and_, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.agents.caller import current_user
from zerolag.agents.models import NativeFeedback, NativeRun
from zerolag.agents.store import Store

MAX_CORRECTION_CHARS = 2000
MAX_HISTORY_RUNS = 20  # earlier turns shown with a rated run
MAX_STATUS_NOTE_CHARS = 500
STATUSES = (
    "received",
    "case_waiting",
    "case_added",
    "preference",
    "duplicate",
    "dismissed",
    "proposed",
    "live",
    "reverted",
)
Status = Literal[
    "received",
    "case_waiting",
    "case_added",
    "preference",
    "duplicate",
    "dismissed",
    "proposed",
    "live",
    "reverted",
]
NO_RUN = "No run with that id."
NO_FEEDBACK = "No feedback on that run."
NO_ITEM = "No feedback with that id."
KEY_HOLDER_ONLY = "Send no X-User-Id to read every user's feedback."
BAD_CURSOR = "That cursor isn't valid; use next from the last page."


def _utc(moment: datetime) -> datetime:
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _iso(moment: datetime) -> str:
    return _utc(moment).isoformat()


def to_dict(row: NativeFeedback) -> dict[str, Any]:
    return {
        "id": row.id,
        "rating": row.rating,
        "correction": row.correction,
        "status": row.status,
        "statusNote": row.status_note,
        "createdAt": _iso(row.created_at),
        "updatedAt": _iso(row.updated_at),
    }


def _scoped(store: Store) -> Any:
    return select(NativeFeedback).where(*store._in_scope(NativeFeedback))


def _mine(run_id: str, user_id: str | None) -> Any:
    """No user is one user too: its key is the empty string."""
    return and_(NativeFeedback.run_id == run_id, NativeFeedback.user_key == (user_id or ""))


def _by_age(query: Any) -> Any:
    return query.order_by(NativeFeedback.created_at, NativeFeedback.id)


async def own(store: Store, run_id: str, user_id: str | None) -> NativeFeedback | None:
    async with store.sessions() as s:
        rows = await s.execute(_by_age(_scoped(store).where(_mine(run_id, user_id))))
        return rows.scalars().first()


async def rate(
    store: Store, run: NativeRun, user_id: str | None, rating: str, correction: str | None
) -> NativeFeedback:
    """One rating per run per user: a new one replaces the old and resets its status. Two
    first ratings at once: the loser hits the unique constraint and updates the winner's."""
    attempt = 0
    while True:
        now = datetime.now(UTC)
        async with store.sessions() as s:
            rows = await s.execute(_by_age(_scoped(store).where(_mine(run.id, user_id))))
            row = rows.scalars().first()
            if row is None:
                row = NativeFeedback(
                    **store.scope_values(),
                    id=f"fbk_{secrets.token_hex(6)}",
                    run_id=run.id,
                    user_id=user_id,
                    user_key=user_id or "",
                    created_at=now,
                )
                s.add(row)
            row.rating, row.correction = rating, correction
            row.status, row.status_note, row.updated_at = "received", None, now
            try:
                await s.commit()
            except IntegrityError:
                attempt += 1
                if attempt > 1:
                    raise
                continue
            return row


def _cursor(row: NativeFeedback) -> str:
    """Text safe in a query string: the time in UTC with a Z, then the id."""
    stamp = _utc(row.updated_at).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    return f"{stamp}|{row.id}"


def _parse_cursor(cursor: str) -> tuple[datetime, str]:
    try:
        stamp, _, item = cursor.partition("|")
        if not item:
            raise ValueError(cursor)
        return _utc(datetime.fromisoformat(stamp)), item
    except ValueError:
        raise HTTPException(400, BAD_CURSOR) from None


async def since(
    store: Store, cursor: str | None, limit: int
) -> tuple[list[NativeFeedback], str | None]:
    """Every user's feedback ordered by `updated_at, id`, after the cursor. A status write
    moves an item to the end of the feed, so it re-appears once."""
    query = _scoped(store).order_by(NativeFeedback.updated_at, NativeFeedback.id).limit(limit + 1)
    if cursor:
        at, item = _parse_cursor(cursor)
        query = query.where(
            or_(
                NativeFeedback.updated_at > at,
                and_(NativeFeedback.updated_at == at, NativeFeedback.id > item),
            )
        )
    async with store.sessions() as s:
        rows = list((await s.execute(query)).scalars())
    more = len(rows) > limit
    rows = rows[:limit]
    return rows, (_cursor(rows[-1]) if more else None)


async def set_status(store: Store, feedback_id: str, status: str, note: str | None) -> bool:
    async with store.sessions() as s:
        row = (
            await s.execute(_scoped(store).where(NativeFeedback.id == feedback_id))
        ).scalar_one_or_none()
        if row is None:
            return False
        row.status, row.status_note, row.updated_at = status, note, datetime.now(UTC)
        await s.commit()
    return True


async def history(session: AsyncSession, store: Store, run: NativeRun) -> list[dict[str, Any]]:
    """The turns of a conversation before a rated run, oldest first."""
    if run.conversation_id is None:
        return []
    turns = (
        await session.execute(
            select(NativeRun)
            .where(
                *store._in_scope(NativeRun),
                NativeRun.conversation_id == run.conversation_id,
                NativeRun.status == "succeeded",
                NativeRun.seq < run.seq,
            )
            .order_by(NativeRun.seq.desc())
            .limit(MAX_HISTORY_RUNS)
        )
    ).scalars()
    messages: list[dict[str, Any]] = []
    for turn in reversed(list(turns)):
        messages.append({"role": "user", "content": json.loads(turn.input_json)})
        messages.append({"role": "assistant", "content": turn.output})
    return messages


# ---- the routes ----


class RatingIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rating: Literal["up", "down"]
    correction: str | None = Field(default=None, max_length=MAX_CORRECTION_CHARS)


class StatusIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Status
    note: str | None = Field(default=None, max_length=MAX_STATUS_NOTE_CHARS)


def _runner(request: Request) -> Any:
    return request.app.state.runner


def _key_holder_only() -> None:
    if current_user() is not None:
        raise HTTPException(403, KEY_HOLDER_ONLY)


def router() -> APIRouter:
    r = APIRouter()

    @r.post("/v1/runs/{run_id}/feedback")
    async def rate_run(run_id: str, body: RatingIn, request: Request) -> dict[str, Any]:
        runner = _runner(request)
        user = current_user()
        run = await runner.get(run_id, user)
        if run is None:
            raise HTTPException(404, NO_RUN)
        correction = (body.correction or "").strip() or None
        return to_dict(await rate(runner.store, run, user, body.rating, correction))

    @r.get("/v1/runs/{run_id}/feedback")
    async def get_feedback(run_id: str, request: Request) -> dict[str, Any]:
        runner = _runner(request)
        user = current_user()
        row = await own(runner.store, run_id, user)
        if row is None or await runner.get(run_id, user) is None:
            raise HTTPException(404, NO_FEEDBACK)
        return to_dict(row)

    @r.get("/v1/feedback")
    async def list_feedback(
        request: Request,
        since_: Annotated[str | None, Query(alias="since")] = None,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
    ) -> dict[str, Any]:
        _key_holder_only()
        runner = _runner(request)
        store: Store = runner.store
        rows, next_cursor = await since(store, since_, limit)
        items = []
        async with store.sessions() as s:
            runs = {
                run.id: run
                for run in (
                    await s.execute(
                        select(NativeRun).where(
                            *store._in_scope(NativeRun),
                            NativeRun.id.in_({f.run_id for f in rows}),
                        )
                    )
                ).scalars()
            }
            for f in rows:
                run = runs.get(f.run_id)
                items.append(
                    {
                        "id": f.id,
                        "runId": f.run_id,
                        "userId": f.user_id,
                        "rating": f.rating,
                        "correction": f.correction,
                        "status": f.status,
                        "createdAt": _iso(f.created_at),
                        "updatedAt": _iso(f.updated_at),
                        "run": None
                        if run is None
                        else {
                            "input": json.loads(run.input_json),
                            "output": run.output,
                            "conversationId": run.conversation_id,
                            "createdAt": _iso(run.created_at),
                        },
                        "history": []
                        if run is None or not runner.chat
                        else await history(s, store, run),
                    }
                )
        return {"items": items, "next": next_cursor}

    @r.put("/v1/feedback/{feedback_id}/status", status_code=204)
    async def put_status(feedback_id: str, body: StatusIn, request: Request) -> Response:
        _key_holder_only()
        if not await set_status(_runner(request).store, feedback_id, body.status, body.note):
            raise HTTPException(404, NO_ITEM)
        return Response(status_code=204)

    return r
