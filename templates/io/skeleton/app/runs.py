"""The one `run()` every surface (REST, MCP, A2A) calls: one input → one output.

A run may call the agent's tools (see `tools.run_loop`). Every run is recorded, with its
tool calls, whatever happens; a bad input is refused before anything runs.
"""

import json
import logging
import re
import time

from sqlalchemy.ext.asyncio import AsyncSession

from . import feedback
from .caller import current_user
from .model import Model, ModelError
from .schema import check as check_schema
from .settings import Settings
from .store import UNEXPECTED, Run, Store, check_input, log_line, new_run_id
from .tools import SYSTEM_SUFFIX, RunState, ToolAdapter, run_loop

log = logging.getLogger("agent.runs")

INVALID_JSON = "The reply wasn't valid JSON"
JSON_INSTRUCTION = (
    "\n\n## Output format\n\nAnswer with a single JSON value and nothing else: "
    "no prose and no code fences."
)


class Runner(Store):
    """Owns the run history, the model and the tools; `run()` is the agent."""

    def __init__(self, settings: Settings, model: Model, tools: ToolAdapter | None = None) -> None:
        super().__init__(settings.database_url)
        self.model = model
        self.tools = tools or ToolAdapter([])
        output = settings.spec.get("output") or {}
        self.output_format = output.get("format", "text")
        self.output_schema = output.get("schema")
        json_part = self._json_instruction() if self.output_format == "json" else ""
        tools_part = SYSTEM_SUFFIX if self.tools.specs else ""
        self.system = settings.prompt + tools_part + json_part

    async def _delete_user_extra(self, session: AsyncSession, user_id: str) -> int:
        return await feedback.delete_user(session, user_id)

    async def run(self, input: str, conversation_id: str | None = None) -> Run:
        """`io` has no conversations; `conversation_id` is only recorded, for callers that
        track their own. Raises `InvalidInput` (nothing is run or recorded)."""
        check_input(input)
        started = time.monotonic()
        run_id = new_run_id()
        state = RunState()
        text: str | None = None
        error: str | None = None
        try:
            text = await run_loop(
                self.model,
                self.system,
                [{"role": "user", "content": input}],
                self.tools,
                run_id,
                state,
            )
            if self.output_format == "json":
                text, error = self._check_json(text, state.usage.truncated)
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
            user_id=current_user(),
            latency_ms=int((time.monotonic() - started) * 1000),
            run_id=run_id,
            tool_calls=state.calls,
        )
        log.info(log_line(run, usage.truncated))
        return run

    async def conversation_for_context(self, context_id: str) -> str | None:
        """An A2A context is not a conversation here: each message stands alone."""
        return None

    def _json_instruction(self) -> str:
        if not self.output_schema:
            return JSON_INSTRUCTION
        schema = json.dumps(self.output_schema, indent=2)
        return f"{JSON_INSTRUCTION} It must match this JSON Schema:\n\n```json\n{schema}\n```"

    def _check_json(self, text: str, truncated: bool) -> tuple[str, str | None]:
        text = _strip_fence(text)
        if truncated:  # cut off at the token limit: not a whole answer, even if it parses
            return text, INVALID_JSON
        try:
            value = json.loads(text)
        except (ValueError, RecursionError):
            return text, INVALID_JSON
        if self.output_schema and (problem := check_schema(value, self.output_schema)):
            return text, problem
        return text, None


_FENCE = re.compile(r"^```[a-zA-Z]*\s*\n(.*)\n```$", re.DOTALL)


def _strip_fence(text: str) -> str:
    match = _FENCE.match(text.strip())
    return match.group(1).strip() if match else text.strip()
