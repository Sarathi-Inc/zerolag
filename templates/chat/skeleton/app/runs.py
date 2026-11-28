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

from sqlalchemy import DateTime, String, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, mapped_column

from .model import Model, ModelError, Usage
from .settings import Settings
from .store import (
    MAX_ID_CHARS,
    UNEXPECTED,
    Base,
    InvalidInput,
    Run,
    Store,
    check_input,
    log_line,
    new_run_id,
)
from .tools import SYSTEM_SUFFIX, ToolAdapter, run_loop

log = logging.getLogger("agent.runs")

MAX_HISTORY_TURNS = 40  # earlier turns sent with each message


class ConversationNotFound(LookupError):
    pass


class Conversation(Base):
    __tablename__ = "conversations"

    id: Mapped[str] = mapped_column(String(MAX_ID_CHARS), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Runner(Store):
    """Owns the run history, the conversations, the model and the tools; `run()` is the
    agent."""

    def __init__(self, settings: Settings, model: Model, tools: ToolAdapter | None = None) -> None:
        super().__init__(settings.database_url)
        self.model = model
        self.tools = tools or ToolAdapter([])
        self.system = settings.prompt + (SYSTEM_SUFFIX if self.tools.specs else "")

    async def new_conversation(self, conversation_id: str | None = None) -> Conversation:
        conv = Conversation(
            id=conversation_id or f"conv_{uuid.uuid4().hex}", created_at=datetime.now(UTC)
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
            if await s.get(Conversation, context_id) is not None:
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
        messages = await self._history(conversation_id) if conversation_id else []
        messages.append({"role": "user", "content": input})
        started = time.monotonic()
        run_id = new_run_id()
        trace: list[dict[str, Any]] = []
        text: str | None = None
        usage = Usage()
        error: str | None = None
        try:
            text, usage = await run_loop(
                self.model, self.system, messages, self.tools, run_id, trace
            )
        except ModelError as e:
            error = str(e)
        except Exception:
            log.exception("A run failed unexpectedly")
            error = UNEXPECTED
        run = await self.record(
            model=self.model.model,
            input=input,
            output=text,
            usage=usage,
            error=error,
            conversation_id=conversation_id,
            latency_ms=int((time.monotonic() - started) * 1000),
            run_id=run_id,
            tool_calls=trace,
        )
        log.info(log_line(run, usage.truncated))
        return run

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
