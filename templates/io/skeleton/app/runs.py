"""Runs: the one `run()` every surface calls, and the run history it records.

Each call is one model call with the agent's prompt, stored as a row in `runs`
(SQLite by default, Postgres when `DATABASE_URL` says so).
"""

import json
import logging
import re
import time
import uuid
from datetime import UTC, datetime
from typing import Any

import jsonschema
from sqlalchemy import JSON, DateTime, Integer, String, Text, select
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from .model import Model, ModelError, Usage

log = logging.getLogger("agent.runs")

INVALID_JSON = "The reply wasn't valid JSON"
JSON_INSTRUCTION = (
    "\n\n## Output format\n\nAnswer with a single JSON value and nothing else: "
    "no prose and no code fences."
)


class Base(DeclarativeBase):
    pass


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
    conversation_id: Mapped[str | None] = mapped_column(String(200), nullable=True, index=True)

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

    def __init__(self, database_url: str, model: Model, prompt: str, output: dict[str, Any]):
        self.engine: AsyncEngine = create_async_engine(database_url)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        self.model = model
        self.output_format = output.get("format", "text")
        self.output_schema = output.get("schema")
        self.system = prompt + (self._json_instruction() if self.output_format == "json" else "")

    async def start(self) -> None:
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    async def stop(self) -> None:
        await self.engine.dispose()

    async def run(self, input: str, conversation_id: str | None = None) -> Run:
        """One input → one output. `io` has no conversations; `conversation_id` is only
        recorded, for callers that track their own."""
        started = time.monotonic()
        text: str | None = None
        usage = Usage()
        error: str | None = None
        try:
            text, usage = await self.model.complete(
                self.system, [{"role": "user", "content": input}]
            )
            if self.output_format == "json":
                text, error = self._check_json(text)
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

    def _json_instruction(self) -> str:
        if not self.output_schema:
            return JSON_INSTRUCTION
        schema = json.dumps(self.output_schema, indent=2)
        return f"{JSON_INSTRUCTION} It must match this JSON Schema:\n\n```json\n{schema}\n```"

    def _check_json(self, text: str) -> tuple[str, str | None]:
        text = _strip_fence(text)
        try:
            value = json.loads(text)
        except ValueError:
            return text, INVALID_JSON
        if self.output_schema:
            try:
                jsonschema.validate(value, self.output_schema)
            except jsonschema.ValidationError as e:
                return text, f"The reply didn't match the output schema: {e.message}"
        return text, None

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


_FENCE = re.compile(r"^```[a-zA-Z]*\s*\n(.*)\n```$", re.DOTALL)


def _strip_fence(text: str) -> str:
    match = _FENCE.match(text.strip())
    return match.group(1).strip() if match else text.strip()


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
