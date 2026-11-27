"""Runs: the one `run()` every surface calls, and the history it records.

Each message is one run. In a conversation, the earlier turns that succeeded are sent along
with it. Conversations and runs live in one database (SQLite by default, Postgres when
`DATABASE_URL` says so).
"""

import json
import logging
import time
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import JSON, DateTime, Integer, String, Text, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from .model import Model, ModelError, Usage

log = logging.getLogger("agent.runs")

MAX_HISTORY_TURNS = 40  # earlier turns sent with each message
MAX_ID_CHARS = 200


class ConversationNotFound(LookupError):
    pass


class Base(DeclarativeBase):
    pass


class Conversation(Base):
    __tablename__ = "conversations"

    id: Mapped[str] = mapped_column(String(MAX_ID_CHARS), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Run(Base):
    __tablename__ = "runs"

    seq: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    id: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(
        String(16)
    )  # succeeded | failed (queued | running reserved)
    input: Mapped[Any] = mapped_column(JSON)
    output: Mapped[str | None] = mapped_column(Text, nullable=True)
    model: Mapped[str] = mapped_column(String(200))
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    conversation_id: Mapped[str | None] = mapped_column(
        String(MAX_ID_CHARS), nullable=True, index=True
    )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "created_at": self.created_at.isoformat(),
            "status": self.status,
            "input": self.input,
            "output": self.output,
            "model": self.model,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "latency_ms": self.latency_ms,
            "error": self.error,
            "conversation_id": self.conversation_id,
        }


class Runner:
    """Owns the database and the model; `run()` is the agent."""

    def __init__(self, database_url: str, model: Model, prompt: str):
        self.engine: AsyncEngine = create_async_engine(database_url)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        self.model = model
        self.system = prompt

    async def start(self) -> None:
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    async def stop(self) -> None:
        await self.engine.dispose()

    async def new_conversation(self, conversation_id: str | None = None) -> Conversation:
        conv = Conversation(
            id=conversation_id or f"conv_{uuid.uuid4().hex}", created_at=datetime.now(UTC)
        )
        async with self.sessions() as s:
            s.add(conv)
            await s.commit()
        return conv

    async def ensure_conversation(self, conversation_id: str) -> None:
        """Make sure a conversation with this id exists (an A2A context id, say)."""
        if len(conversation_id) > MAX_ID_CHARS:
            raise ValueError(f"A conversation id has at most {MAX_ID_CHARS} characters.")
        async with self.sessions() as s:
            if await s.get(Conversation, conversation_id) is not None:
                return
        try:
            await self.new_conversation(conversation_id)
        except IntegrityError:
            pass  # created concurrently

    async def run(self, input: str, conversation_id: str | None = None) -> Run:
        """One message → one reply. With a conversation, its earlier turns go along.
        Raises `ConversationNotFound` for an unknown conversation id."""
        messages = await self._history(conversation_id) if conversation_id else []
        messages.append({"role": "user", "content": input})
        started = time.monotonic()
        text: str | None = None
        usage = Usage()
        error: str | None = None
        try:
            text, usage = await self.model.complete(self.system, messages)
        except ModelError as e:
            error = str(e)
        return await self._record(
            input, text, usage, error, conversation_id, int((time.monotonic() - started) * 1000)
        )

    async def get(self, run_id: str) -> Run | None:
        async with self.sessions() as s:
            return (await s.execute(select(Run).where(Run.id == run_id))).scalar_one_or_none()

    async def page(self, limit: int, cursor: int | None) -> tuple[list[Run], int | None]:
        """Newest first. The cursor is the `seq` of the last run on the previous page."""
        query = select(Run).order_by(Run.seq.desc()).limit(limit + 1)
        if cursor is not None:
            query = query.where(Run.seq < cursor)
        async with self.sessions() as s:
            rows = list((await s.execute(query)).scalars())
        more = len(rows) > limit
        rows = rows[:limit]
        return rows, (rows[-1].seq if more else None)

    async def _history(self, conversation_id: str) -> list[dict[str, Any]]:
        async with self.sessions() as s:
            if await s.get(Conversation, conversation_id) is None:
                raise ConversationNotFound(conversation_id)
            turns = (
                await s.execute(
                    select(Run)
                    .where(Run.conversation_id == conversation_id, Run.status == "succeeded")
                    .order_by(Run.seq.desc())
                    .limit(MAX_HISTORY_TURNS)
                )
            ).scalars()
        messages: list[dict[str, Any]] = []
        for turn in reversed(list(turns)):
            messages.append({"role": "user", "content": turn.input})
            messages.append({"role": "assistant", "content": turn.output})
        return messages

    async def _record(
        self,
        input: Any,
        output: str | None,
        usage: Usage,
        error: str | None,
        conversation_id: str | None,
        latency_ms: int,
    ) -> Run:
        run = Run(
            id=f"run_{uuid.uuid4().hex}",
            created_at=datetime.now(UTC),
            status="failed" if error else "succeeded",
            input=input,
            output=output,
            model=self.model.model,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            latency_ms=latency_ms,
            error=error,
            conversation_id=conversation_id,
        )
        async with self.sessions() as s:
            s.add(run)
            await s.commit()
        _log(run)
        return run


def _log(run: Run) -> None:
    """One structured line per run, with OpenTelemetry semantic-convention field names."""
    log.info(
        json.dumps(
            {
                "event": "run",
                "run.id": run.id,
                "run.status": run.status,
                "gen_ai.request.model": run.model,
                "gen_ai.usage.input_tokens": run.input_tokens,
                "gen_ai.usage.output_tokens": run.output_tokens,
                "duration_ms": run.latency_ms,
                "conversation.id": run.conversation_id,
                "error.message": run.error,
            }
        )
    )
