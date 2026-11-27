"""The one `run()` every surface (REST, MCP, A2A) calls: one input → one output.

Every run is recorded, whatever happens; a bad input is refused before anything runs.
"""

import json
import logging
import re
import time

import jsonschema

from .model import Model, ModelError, Usage
from .settings import Settings
from .store import UNEXPECTED, Run, Store, check_input, log_line

log = logging.getLogger("agent.runs")

INVALID_JSON = "The reply wasn't valid JSON"
JSON_INSTRUCTION = (
    "\n\n## Output format\n\nAnswer with a single JSON value and nothing else: "
    "no prose and no code fences."
)


class Runner(Store):
    """Owns the run history and the model; `run()` is the agent."""

    def __init__(self, settings: Settings, model: Model) -> None:
        super().__init__(settings.database_url)
        self.model = model
        output = settings.spec.get("output") or {}
        self.output_format = output.get("format", "text")
        self.output_schema = output.get("schema")
        json_part = self._json_instruction() if self.output_format == "json" else ""
        self.system = settings.prompt + json_part

    async def run(self, input: str, conversation_id: str | None = None) -> Run:
        """`io` has no conversations; `conversation_id` is only recorded, for callers that
        track their own. Raises `InvalidInput` (nothing is run or recorded)."""
        check_input(input)
        started = time.monotonic()
        text: str | None = None
        usage = Usage()
        error: str | None = None
        try:
            text, usage = await self.model.complete(
                self.system, [{"role": "user", "content": input}]
            )
            if self.output_format == "json":
                text, error = self._check_json(text, usage.truncated)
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
        if self.output_schema:
            try:
                jsonschema.validate(value, self.output_schema)
            except jsonschema.SchemaError as e:
                return text, f"The output schema isn't a valid JSON Schema: {e.message}"
            except jsonschema.ValidationError as e:
                return text, f"The reply didn't match the output schema: {e.message}"
            except RecursionError:
                return text, "The reply didn't match the output schema: it is nested too deeply."
        return text, None


_FENCE = re.compile(r"^```[a-zA-Z]*\s*\n(.*)\n```$", re.DOTALL)


def _strip_fence(text: str) -> str:
    match = _FENCE.match(text.strip())
    return match.group(1).strip() if match else text.strip()
