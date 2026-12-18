"""The one `run()` every surface (REST, MCP, A2A) calls: one message → one reply.

Each message is one run. In a conversation, the earlier turns that succeeded are sent along
with it. A run may call the agent's tools (see `tools.run_loop`). Every run is recorded,
with its tool calls, whatever happens; a bad input is refused before anything runs.
"""

import logging
import time
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import DateTime, String, delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from . import feedback, memory
from .caller import current_user
from .model import Model, ModelError
from .settings import Settings
from .store import (
    MAX_ID_CHARS,
    UNEXPECTED,
    Base,
    ConversationNotFound,
    InvalidInput,
    Run,
    Store,
    check_input,
    log_line,
    new_run_id,
)
from .tools import SYSTEM_SUFFIX, RunState, ToolAdapter, run_loop, system_suffix

log = logging.getLogger("agent.runs")

MAX_HISTORY_TURNS = 40  # earlier turns sent with each message


class Conversation(Base):
    __tablename__ = "conversations"

    id: Mapped[str] = mapped_column(String(MAX_ID_CHARS), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    user_id: Mapped[str | None] = mapped_column(String(MAX_ID_CHARS), nullable=True)


class Runner(Store):
    """Owns the run history, the conversations, the model and the tools; `run()` is the
    agent."""

    def __init__(self, settings: Settings, model: Model, tools: ToolAdapter | None = None) -> None:
        super().__init__(settings.database_url)
        self.model = model
        self.tools = tools or ToolAdapter([])
        self.system = settings.prompt + system_suffix(self.tools)
        self._prompt = settings.prompt
        self.memory = memory.MemoryConfig.load(settings.root)  # None: memory is off

    async def start(self) -> None:
        await super().start()
        if self.memory is not None:
            await self._sweep()

    async def _sweep(self) -> None:
        assert self.memory is not None
        try:
            await memory.maybe_sweep(self.sessions, self.memory, datetime.now(UTC))
        except Exception:
            log.exception("The memory sweep failed")

    async def new_conversation(self, conversation_id: str | None = None) -> Conversation:
        conv = Conversation(
            id=conversation_id or f"conv_{uuid.uuid4().hex}",
            created_at=datetime.now(UTC),
            user_id=current_user(),
        )
        async with self.sessions() as s:
            s.add(conv)
            await s.commit()
        return conv

    async def conversation_for_context(self, context_id: str) -> str | None:
        """An A2A context is a conversation: create it on first use."""
        if len(context_id) > MAX_ID_CHARS:
            raise InvalidInput(f"A context id has at most {MAX_ID_CHARS} characters.")
        async with self.sessions() as s:
            existing = await s.get(Conversation, context_id)
            if existing is not None:
                if existing.user_id != current_user():
                    raise ConversationNotFound(context_id)
                return context_id
        try:
            await self.new_conversation(context_id)
        except IntegrityError:
            pass  # created concurrently
        return context_id

    async def run(self, input: str, conversation_id: str | None = None) -> Run:
        """Raises `InvalidInput`, or `ConversationNotFound` for an unknown conversation id
        (nothing is run or recorded)."""
        check_input(input)
        user_id = current_user()
        system, tools = self.system, self.tools
        if self.memory is not None:
            await self._sweep()
            if user_id is not None:
                about = await memory.block(self.sessions, user_id, self.memory)
                tools = memory.MemoryTools(self.tools, self.sessions, user_id)
                system = f"{self._prompt}{SYSTEM_SUFFIX}{self.tools.skills_text}\n\n{about}"
        messages = await self._history(conversation_id, user_id) if conversation_id else []
        messages.append({"role": "user", "content": input})
        started = time.monotonic()
        run_id = new_run_id()
        state = RunState()
        text: str | None = None
        error: str | None = None
        try:
            text = await run_loop(self.model, system, messages, tools, run_id, state)
        except ModelError as e:
            error = str(e)
        except Exception:
            log.exception("A run failed unexpectedly")
            error = UNEXPECTED
        usage = state.usage
        run = await self.record(
            model=self.model.model,
            input=input,
            output=text,
            usage=usage,
            error=error,
            conversation_id=conversation_id,
            user_id=user_id,
            latency_ms=int((time.monotonic() - started) * 1000),
            run_id=run_id,
            tool_calls=state.calls,
        )
        log.info(log_line(run, usage.truncated))
        return run

    async def _delete_user_extra(self, session: AsyncSession, user_id: str) -> int:
        result = await session.execute(delete(Conversation).where(Conversation.user_id == user_id))
        return (
            result.rowcount
            + await memory.delete_user(session, user_id)
            + await feedback.delete_user(session, user_id)
        )

    async def feedback_history(self, session: AsyncSession, run: Run) -> list[dict[str, Any]]:
        """The turns of a conversation before a rated run, oldest first."""
        if run.conversation_id is None:
            return []
        turns = (
            await session.execute(
                select(Run)
                .where(
                    Run.conversation_id == run.conversation_id,
                    Run.status == "succeeded",
                    Run.seq < run.seq,
                )
                .order_by(Run.seq.desc())
                .limit(feedback.MAX_HISTORY_RUNS)
            )
        ).scalars()
        messages: list[dict[str, Any]] = []
        for turn in reversed(list(turns)):
            messages.append({"role": "user", "content": turn.input})
            messages.append({"role": "assistant", "content": turn.output})
        return messages

    async def _history(self, conversation_id: str, user_id: str | None) -> list[dict[str, Any]]:
        async with self.sessions() as s:
            conv = await s.get(Conversation, conversation_id)
            if conv is None or conv.user_id != user_id:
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
