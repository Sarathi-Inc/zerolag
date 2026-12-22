"""The one `run()` every surface (REST, MCP, A2A) calls, for chat and io agents.

Ported from the skeleton's app/runs.py (chat and io). Each message is one run. A chat run
in a conversation sends the earlier turns that succeeded along with it; an io run stands
alone, and a JSON io agent's reply is checked (`output.check_json`). A run may call the
agent's tools (`tools.run_loop`). Every run is recorded in its scope, with its tool calls,
whatever happens; a bad input is refused before anything runs.
"""

import logging
import time
from typing import Any

from zerolag.agents import output
from zerolag.agents.caller import current_user
from zerolag.agents.config import AgentConfig
from zerolag.agents.model import Model, ModelError
from zerolag.agents.models import NativeConversation, NativeRun
from zerolag.agents.store import (
    UNEXPECTED,
    Store,
    UserFilter,
    check_input,
    new_run_id,
)
from zerolag.agents.tools import RunState, ToolAdapter, run_loop, system_suffix

log = logging.getLogger("zerolag.agents.runs")


class Runner:
    """Owns the agent's store (its scope's runs and conversations), the model and the tools;
    `run()` is the agent."""

    def __init__(
        self, config: AgentConfig, store: Store, model: Model, tools: ToolAdapter | None = None
    ) -> None:
        self.config = config
        self.store = store
        self.sessions = store.sessions
        self.model = model
        self.tools = tools or ToolAdapter([])
        self.chat = config.template == "chat"
        json_part = (
            output.json_instruction(config.output_schema)
            if not self.chat and config.output_format == "json"
            else ""
        )
        self.system = config.prompt + system_suffix(self.tools) + json_part
        # Task 5 adds chat memory (the system prompt's "about the user" block and its tools).

    async def get(self, run_id: str, user_id: UserFilter) -> NativeRun | None:
        return await self.store.get(run_id, user_id)

    async def page(
        self, limit: int, cursor: int | None, user_id: UserFilter
    ) -> tuple[list[NativeRun], int | None]:
        return await self.store.page(limit, cursor, user_id)

    async def delete_user(self, user_id: str) -> int:
        return await self.store.delete_user(user_id)

    async def new_conversation(self, conversation_id: str | None = None) -> NativeConversation:
        return await self.store.new_conversation(current_user(), conversation_id)

    async def conversation_for_context(self, context_id: str) -> str | None:
        """A chat agent's A2A context is a conversation, created on first use; an io
        agent's messages each stand alone."""
        if not self.chat:
            return None
        return await self.store.conversation_for_context(context_id, current_user())

    async def run(self, input: str, conversation_id: str | None = None) -> NativeRun:
        """Raises `InvalidInput`, or (chat) `ConversationNotFound` for an unknown
        conversation id; nothing is run or recorded then. An io agent has no conversations:
        `conversation_id` is only recorded, for callers that track their own."""
        check_input(input)
        user_id = current_user()
        messages: list[dict[str, Any]] = []
        if self.chat and conversation_id:
            messages = await self.store.history(conversation_id, user_id)
        messages.append({"role": "user", "content": input})
        started = time.monotonic()
        run_id = new_run_id()
        state = RunState()
        text: str | None = None
        error: str | None = None
        try:
            text = await run_loop(self.model, self.system, messages, self.tools, run_id, state)
            if not self.chat and self.config.output_format == "json":
                text, error = output.check_json(
                    text, state.usage.truncated, self.config.output_schema
                )
        except ModelError as e:
            error = str(e)
        except Exception:
            log.exception("A run failed unexpectedly")
            error = UNEXPECTED
        usage = state.usage
        return await self.store.record(
            model=self.model.model,
            input=input,
            output=text,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            error=error,
            conversation_id=conversation_id,
            user_id=user_id,
            latency_ms=int((time.monotonic() - started) * 1000),
            run_id=run_id,
            tool_calls=state.calls,
            truncated=usage.truncated,
        )
