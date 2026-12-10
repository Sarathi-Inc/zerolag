"""Ratings on runs: a caller rates a run it can read; the key holder lists every user's
feedback and writes back what became of it (its status).

The same file in `chat` and `io`. A run's earlier conversation turns come from the
runner's optional `feedback_history(session, run)`; an agent without conversations has none.
"""

import secrets
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import DateTime, String, Text, UniqueConstraint, and_, delete, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import Mapped, mapped_column

from .caller import current_user
from .store import MAX_ID_CHARS, Base, Run

Sessions = async_sessionmaker[AsyncSession]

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
    """SQLite hands datetimes back without their zone; they are all UTC."""
    return _utc(moment).isoformat()


class Feedback(Base):
    __tablename__ = "feedback"
    __table_args__ = (UniqueConstraint("run_id", "user_key"),)

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    run_id: Mapped[str] = mapped_column(String(40), index=True)
    user_id: Mapped[str | None] = mapped_column(String(MAX_ID_CHARS), nullable=True)
    # user_id or "": unlike a NULL, it takes part in the unique constraint
    user_key: Mapped[str] = mapped_column(String(MAX_ID_CHARS), default="")
    rating: Mapped[str] = mapped_column(String(8))  # up | down
    correction: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(24), default="received")
    status_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "rating": self.rating,
            "correction": self.correction,
            "status": self.status,
            "statusNote": self.status_note,
            "createdAt": _iso(self.created_at),
            "updatedAt": _iso(self.updated_at),
        }


def _mine(run_id: str, user_id: str | None) -> Any:
    """No user is one user too: its key is the empty string."""
    return and_(Feedback.run_id == run_id, Feedback.user_key == (user_id or ""))


def _first(session_rows: Any) -> Feedback | None:
    """The earliest row, so a duplicate from an older version can never fail a read."""
    return session_rows.scalars().first()


def _by_age(query: Any) -> Any:
    return query.order_by(Feedback.created_at, Feedback.id)


async def own(sessions: Sessions, run_id: str, user_id: str | None) -> Feedback | None:
    async with sessions() as s:
        return _first(await s.execute(_by_age(select(Feedback).where(_mine(run_id, user_id)))))


async def rate(
    sessions: Sessions, run: Run, user_id: str | None, rating: str, correction: str | None
) -> Feedback:
    """One rating per run per user: a new one replaces the old and resets its status. Two
    first ratings at once: the loser hits the unique constraint and updates the winner's."""
    attempt = 0
    while True:
        now = datetime.now(UTC)
        async with sessions() as s:
            row = _first(await s.execute(_by_age(select(Feedback).where(_mine(run.id, user_id)))))
            if row is None:
                row = Feedback(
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


def _cursor(row: Feedback) -> str:
    """Text safe in a query string: the time in UTC with a Z, then the id."""
    stamp = _utc(row.updated_at).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    return f"{stamp}|{row.id}"


def _parse_cursor(cursor: str) -> tuple[datetime, str]:
    try:
        stamp, _, item = cursor.partition("|")
        if not item:
            raise ValueError(cursor)
        return datetime.fromisoformat(stamp), item
    except ValueError:
        raise HTTPException(400, BAD_CURSOR) from None


async def since(
    sessions: Sessions, cursor: str | None, limit: int
) -> tuple[list[Feedback], str | None]:
    """Every user's feedback ordered by `updated_at, id`, after the cursor. A status write
    moves an item to the end of the feed, so it re-appears once."""
    query = select(Feedback).order_by(Feedback.updated_at, Feedback.id).limit(limit + 1)
    if cursor:
        at, item = _parse_cursor(cursor)
        query = query.where(
            or_(Feedback.updated_at > at, and_(Feedback.updated_at == at, Feedback.id > item))
        )
    async with sessions() as s:
        rows = list((await s.execute(query)).scalars())
    more = len(rows) > limit
    rows = rows[:limit]
    return rows, (_cursor(rows[-1]) if more else None)


async def set_status(sessions: Sessions, feedback_id: str, status: str, note: str | None) -> bool:
    async with sessions() as s:
        row = await s.get(Feedback, feedback_id)
        if row is None:
            return False
        row.status, row.status_note, row.updated_at = status, note, datetime.now(UTC)
        await s.commit()
    return True


async def delete_user(session: AsyncSession, user_id: str) -> int:
    return (await session.execute(delete(Feedback).where(Feedback.user_id == user_id))).rowcount


# ---- the routes ----

router = APIRouter()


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


@router.post("/v1/runs/{run_id}/feedback")
async def rate_run(run_id: str, body: RatingIn, request: Request) -> dict[str, Any]:
    runner = _runner(request)
    user = current_user()
    run = await runner.get(run_id, user)
    if run is None:
        raise HTTPException(404, NO_RUN)
    correction = (body.correction or "").strip() or None
    return (await rate(runner.sessions, run, user, body.rating, correction)).to_dict()


@router.get("/v1/runs/{run_id}/feedback")
async def get_feedback(run_id: str, request: Request) -> dict[str, Any]:
    runner = _runner(request)
    user = current_user()
    row = await own(runner.sessions, run_id, user)
    if row is None or await runner.get(run_id, user) is None:
        raise HTTPException(404, NO_FEEDBACK)
    return row.to_dict()


@router.get("/v1/feedback")
async def list_feedback(
    request: Request,
    since_: Annotated[str | None, Query(alias="since")] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> dict[str, Any]:
    _key_holder_only()
    runner = _runner(request)
    rows, next_cursor = await since(runner.sessions, since_, limit)
    history = getattr(runner, "feedback_history", None)
    items = []
    async with runner.sessions() as s:
        runs = {
            r.id: r
            for r in (
                await s.execute(select(Run).where(Run.id.in_({f.run_id for f in rows})))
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
                        "input": run.input,
                        "output": run.output,
                        "conversationId": run.conversation_id,
                        "createdAt": _iso(run.created_at),
                    },
                    "history": [] if run is None or history is None else await history(s, run),
                }
            )
    return {"items": items, "next": next_cursor}


@router.put("/v1/feedback/{feedback_id}/status", status_code=204)
async def put_status(feedback_id: str, body: StatusIn, request: Request) -> Response:
    _key_holder_only()
    if not await set_status(_runner(request).sessions, feedback_id, body.status, body.note):
        raise HTTPException(404, NO_ITEM)
    return Response(status_code=204)
