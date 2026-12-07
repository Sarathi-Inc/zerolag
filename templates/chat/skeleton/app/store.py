"""Run history (the `runs` table) and the checks every input gets, on every surface.

SQLite by default, Postgres when `DATABASE_URL` says so.
"""

import json
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Column,
    Connection,
    DateTime,
    Integer,
    String,
    Table,
    Text,
    delete,
    inspect,
    select,
    text,
)
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from .model import Usage
from .tools import short_input

MAX_INPUT_CHARS = 100_000
MAX_ID_CHARS = 200
MAX_LISTED_INPUT = 512  # characters of a tool call's input in the run list
UNEXPECTED = "Something went wrong running the agent."


class ConversationNotFound(LookupError):
    pass


class InvalidInput(ValueError):
    """The input can't be run. The message is safe to show the caller."""


def check_input(text: str) -> None:
    if len(text) > MAX_INPUT_CHARS:
        raise InvalidInput(f"The input is too long (max {MAX_INPUT_CHARS:,} characters).")
    if not text.strip():
        raise InvalidInput("The input is empty.")


class Base(DeclarativeBase):
    pass


class AllUsers:
    """Marks a read across every user's runs (the key holder's `?allUsers=true`)."""


ALL_USERS = AllUsers()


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
    user_id: Mapped[str | None] = mapped_column(String(MAX_ID_CHARS), nullable=True)
    # [{name, input, ok, error?, provider?, latency_ms}], in call order
    tool_calls: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON, nullable=True)

    def to_dict(self, listed: bool = False) -> dict[str, Any]:
        """The run as the API returns it; `listed` (the run list) shortens tool inputs."""
        calls = list(self.tool_calls or [])
        if listed:
            calls = [{**c, "input": short_input(c.get("input"), MAX_LISTED_INPUT)} for c in calls]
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
            "tool_calls": calls,
        }


class Store:
    def __init__(self, database_url: str) -> None:
        self.engine: AsyncEngine = create_async_engine(database_url)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)

    async def start(self) -> None:
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
            await conn.run_sync(_add_missing_columns)
            for table in Base.metadata.sorted_tables:
                if "user_id" in table.columns:
                    await conn.execute(
                        text(
                            f"CREATE INDEX IF NOT EXISTS ix_{table.name}_user_id "
                            f"ON {table.name} (user_id)"
                        )
                    )

    async def stop(self) -> None:
        await self.engine.dispose()

    async def get(self, run_id: str, user_id: "str | None | AllUsers") -> Run | None:
        """A run of another user (no user is a user too) counts as missing. `ALL_USERS`
        (the key holder's `?allUsers=true`) reads any user's run."""
        async with self.sessions() as s:
            run = (await s.execute(select(Run).where(Run.id == run_id))).scalar_one_or_none()
        return run if run is not None and (user_id is ALL_USERS or run.user_id == user_id) else None

    async def page(
        self, limit: int, cursor: int | None, user_id: "str | None | AllUsers"
    ) -> tuple[list[Run], int | None]:
        """This user's runs, newest first. The cursor is the `seq` of the last run on the
        previous page."""
        query = select(Run).order_by(Run.seq.desc()).limit(limit + 1)
        if user_id is not ALL_USERS:
            query = query.where(
                Run.user_id.is_(None) if user_id is None else Run.user_id == user_id
            )
        if cursor is not None:
            query = query.where(Run.seq < cursor)
        async with self.sessions() as s:
            rows = list((await s.execute(query)).scalars())
        more = len(rows) > limit
        rows = rows[:limit]
        return rows, (rows[-1].seq if more else None)

    async def record(
        self,
        *,
        model: str,
        input: Any,
        output: str | None,
        usage: Usage,
        error: str | None,
        conversation_id: str | None,
        user_id: str | None,
        latency_ms: int,
        run_id: str | None = None,
        tool_calls: list[dict[str, Any]] | None = None,
    ) -> Run:
        run = Run(
            id=run_id or new_run_id(),
            created_at=datetime.now(UTC),
            status="failed" if error else "succeeded",
            input=input,
            output=output,
            model=model,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            latency_ms=latency_ms,
            error=error,
            conversation_id=conversation_id,
            user_id=user_id,
            tool_calls=tool_calls or [],
        )
        async with self.sessions() as s:
            s.add(run)
            await s.commit()
        return run

    async def delete_user(self, user_id: str) -> int:
        """Erase one user's data; returns the rows deleted."""
        async with self.sessions() as s:
            count = (await s.execute(delete(Run).where(Run.user_id == user_id))).rowcount
            count += await self._delete_user_extra(s, user_id)
            await s.commit()
        return count

    async def _delete_user_extra(self, session: AsyncSession, user_id: str) -> int:
        """Other tables holding a user's rows (overridden); returns the rows deleted."""
        return 0


def new_run_id() -> str:
    return f"run_{uuid.uuid4().hex}"


def _add_missing_columns(conn: Connection) -> None:
    """Tables made by an older version of the agent get the columns added since (no
    migrations: a new column is always nullable)."""
    for table in Base.metadata.sorted_tables:
        have = {c["name"] for c in inspect(conn).get_columns(table.name)}
        for column in table.columns:
            if column.name not in have:
                _add_column(conn, table, column)


def _add_column(conn: Connection, table: Table, column: Column[Any]) -> None:
    """Add one column; another replica adding it at the same moment is fine."""
    kind = column.type.compile(dialect=conn.dialect)
    if conn.dialect.name == "postgresql":
        conn.execute(
            text(f'ALTER TABLE {table.name} ADD COLUMN IF NOT EXISTS "{column.name}" {kind}')
        )
        return
    try:
        with conn.begin_nested():
            conn.execute(text(f'ALTER TABLE {table.name} ADD COLUMN "{column.name}" {kind}'))
    except OperationalError as e:
        if "duplicate column" not in str(e).lower():
            raise


def log_line(run: Run, truncated: bool) -> str:
    """One structured line per run, with OpenTelemetry semantic-convention field names."""
    return json.dumps(
        {
            "event": "run",
            "run.id": run.id,
            "run.status": run.status,
            "run.truncated": truncated,
            "gen_ai.request.model": run.model,
            "gen_ai.usage.input_tokens": run.input_tokens,
            "gen_ai.usage.output_tokens": run.output_tokens,
            "duration_ms": run.latency_ms,
            "conversation.id": run.conversation_id,
            "run.tool_calls": len(run.tool_calls or []),
            "error.message": run.error,
        }
    )
