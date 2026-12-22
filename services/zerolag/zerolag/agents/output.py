"""io's JSON output rules: the prompt's output-format section and the check every JSON reply
gets (ported from the io skeleton's app/runs.py and app/schema.py).

The skeleton's schema.py is a copy of `zerolag/generate/schema.py` plus a `check` function;
the two differ only in how a pattern that runs out of time is reported. `check` here runs on
generate/schema's own validator, vetting and time budget, and words every outcome as the
skeleton's `check` did.
"""

import json
import re
import time
from typing import Any

from jsonschema import ValidationError
from jsonschema.exceptions import best_match

from zerolag.generate import schema as safe_schema

INVALID_JSON = "The reply wasn't valid JSON"
JSON_INSTRUCTION = (
    "\n\n## Output format\n\nAnswer with a single JSON value and nothing else: "
    "no prose and no code fences."
)
TIMED_OUT = "The reply couldn't be checked against the output shape in time."


def json_instruction(schema: dict[str, Any] | None) -> str:
    if not schema:
        return JSON_INSTRUCTION
    shown = json.dumps(schema, indent=2)
    return f"{JSON_INSTRUCTION} It must match this JSON Schema:\n\n```json\n{shown}\n```"


def check_json(text: str, truncated: bool, schema: dict[str, Any] | None) -> tuple[str, str | None]:
    """The reply without a code fence, and the run's error (None when it is good JSON that
    matches `schema`)."""
    text = _strip_fence(text)
    if truncated:  # cut off at the token limit: not a whole answer, even if it parses
        return text, INVALID_JSON
    try:
        value = json.loads(text)
    except (ValueError, RecursionError):
        return text, INVALID_JSON
    if schema and (problem := check(value, schema)):
        return text, problem
    return text, None


def check(value: Any, schema: dict[str, Any]) -> str | None:
    """None when `value` matches `schema`, else a plain sentence saying why not."""
    token = safe_schema._deadline.set(time.monotonic() + safe_schema.TIME_BUDGET)
    try:
        safe_schema.vet_schema(schema)
        error = best_match(safe_schema.SafeValidator(schema).iter_errors(value))
    except safe_schema.PatternTooSlow:  # the engine ran out of memory or stack compiling
        return TIMED_OUT
    except ValueError as e:
        return f"The output schema isn't a valid JSON Schema: {e}"
    except ValidationError as e:  # a pattern that couldn't be evaluated, or ran out of time
        if e.message == safe_schema.TIMEOUT_SENTENCE:
            return TIMED_OUT
        return f"The output schema isn't a valid JSON Schema: {e.message}"
    except RecursionError:
        return "The reply didn't match the output schema: it is nested too deeply."
    finally:
        safe_schema._deadline.reset(token)
    if error is not None:
        return f"The reply didn't match the output schema: {error.message}"
    return None


_FENCE = re.compile(r"^```[a-zA-Z]*\s*\n(.*)\n```$", re.DOTALL)


def _strip_fence(text: str) -> str:
    match = _FENCE.match(text.strip())
    return match.group(1).strip() if match else text.strip()
