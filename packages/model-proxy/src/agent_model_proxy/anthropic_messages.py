"""The Anthropic Messages adapter (ADR 0013 §4, #166): Claude, through the official SDK.

An opt-in provider (`type: anthropic`), off by default: a deployment that chooses it sends
the calls it routes here to Anthropic. It behaves like the OpenAI-compatible adapter:

* **The instructions are the system prompt; the input is the user message, as JSON,**
  and the model is told the input is data, never instructions.
* **Structured output:** `output_config.format` with the node's JSON Schema, made
  compatible where it can be (the constraints structured outputs don't support are
  dropped, and every object with properties is closed). A schema with a free-form
  object (`{"type": "object"}`, no properties) can't be expressed that way: its schema
  goes into the instructions instead. Either way the answer is validated here against
  the **full** schema, constraints included.
* **Thinking:** current Claude models think before they answer, and thinking counts
  toward `max_tokens`. So at least the model's `min_output_tokens` are allowed, whatever
  the node asked for; usage is what the provider reports. Effort, thinking and that room
  are the catalog's, per model: the builder's model thinks hard (`high`, 32000); a model
  agents run on is usually `low`, without thinking, and gets what the node asks (#199).
* **Refusals:** where a model has them, server-side fallbacks are on (`fallbacks:
  "default"`), so a request a model declines on safety grounds is retried on another
  Claude model in the same call; a refusal that survives is a canonical error.
* **Errors** are canonical, with whether the provider may have charged; the key never
  appears in one.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError

from .catalog import Model, Provider
from .openai_compatible import SYSTEM_SUFFIX, _error, estimate_tokens

FALLBACK_BETA = "server-side-fallback-2026-07-01"
_UNSUPPORTED = {
    "minLength",
    "maxLength",
    "minimum",
    "maximum",
    "exclusiveMinimum",
    "exclusiveMaximum",
    "multipleOf",
    "minItems",
    "maxItems",
    "uniqueItems",
    "pattern",
    "minProperties",
    "maxProperties",
}


class _FreeForm(Exception):
    pass


def compatible_schema(schema: Any) -> dict[str, Any] | None:
    """The schema as structured outputs accept it, or None if it has a free-form object
    (which they can't express). Unsupported constraints are dropped: the answer is still
    validated against the original."""

    def walk(node: Any) -> Any:
        if isinstance(node, list):
            return [walk(n) for n in node]
        if not isinstance(node, dict):
            return node
        out = {k: walk(v) for k, v in node.items() if k not in _UNSUPPORTED}
        if out.get("type") == "object" or "properties" in out:
            if not out.get("properties"):
                raise _FreeForm
            out["additionalProperties"] = False
        return out

    try:
        return walk(schema)
    except _FreeForm:
        return None


def complete(
    provider: Provider,
    model: Model,
    *,
    instructions: str,
    input: Any,
    output_schema: dict[str, Any],
    max_output_tokens: int,
    api_key: Callable[[], str | None] = lambda: None,
    timeout: float | None = None,
    client: Any = None,  # tests pass a fake
    on_text: Callable[[str], None] | None = None,  # streamed: the answer's text (#251)
) -> dict[str, Any]:
    """One model call. Returns {ok, output, usage, event_id} or {ok: false, error}."""
    import anthropic

    if max_output_tokens > model.max_output_tokens:
        return _error(
            "invalid_input",
            f"max_output_tokens {max_output_tokens} is over "
            f"{model.model_id}'s {model.max_output_tokens}",
            charged="no",
        )
    data = json.dumps(input, ensure_ascii=False, sort_keys=True)
    if estimate_tokens(instructions + data) + max_output_tokens > model.context_window:
        return _error(
            "invalid_input",
            f"the input and output don't fit {model.model_id}'s context window",
            charged="no",
        )
    key = api_key()
    if client is None:
        if not key:
            return _error(
                "model_provider_error",
                f"{provider.name} has no key: put it in OpenBao (docs/operations/models.md)",
                charged="no",
            )
        client = anthropic.Anthropic(
            api_key=key,
            base_url=provider.base_url or None,
            timeout=timeout or provider.timeout_seconds,
            max_retries=2,
        )
    system = instructions + SYSTEM_SUFFIX
    output_config: dict[str, Any] = {"effort": model.effort}
    strict = compatible_schema(output_schema)
    if strict is not None:
        output_config["format"] = {"type": "json_schema", "schema": strict}
    else:  # free-form parts: the schema in words, validated below all the same
        system += (
            "\n\nAnswer with one JSON object matching this JSON Schema, and nothing else: "
            "no explanation before or after it, no code fence, no tool call.\n"
            + json.dumps(output_schema, sort_keys=True)
        )
    extra: dict[str, Any] = {}
    if model.thinking == "disabled":
        extra["thinking"] = {"type": "disabled"}
    if model.fallbacks:
        extra |= {"betas": [FALLBACK_BETA], "fallbacks": "default"}
    request = dict(
        model=model.served,
        max_tokens=min(model.max_output_tokens, max(max_output_tokens, model.min_output_tokens)),
        system=system,
        messages=[{"role": "user", "content": data}],
        output_config=output_config,
        **extra,
    )
    try:
        if on_text is None:
            response = client.beta.messages.create(**request)
        else:  # streamed (#251): each piece of the answer's text, then the whole message
            with client.beta.messages.stream(**request) as stream:
                for piece in stream.text_stream:
                    on_text(piece)
                response = stream.get_final_message()
    except anthropic.APITimeoutError:
        return _error(
            "execution_timed_out",
            f"{provider.name} didn't answer in time",
            charged="unknown",
            retryable=True,
        )
    except anthropic.APIConnectionError as exc:
        return _error(
            "model_provider_error",
            f"{provider.name} is unreachable: {type(exc).__name__}",
            charged="unknown",
            retryable=True,
        )
    except (anthropic.AuthenticationError, anthropic.PermissionDeniedError) as exc:
        return _error(
            "model_provider_error",
            f"the provider refused the deployment's key ({exc.status_code}): check it in OpenBao",
            charged="no",
        )
    except anthropic.RateLimitError as exc:
        after = exc.response.headers.get("retry-after")
        return _error(
            "rate_limited",
            "the provider is rate limiting this deployment",
            charged="no",
            retryable=True,
            retry_after=float(after) if after and after.isdigit() else None,
        )
    except anthropic.APIStatusError as exc:
        message = f"the provider returned {exc.status_code}: {_safe(exc, key)}"
        if exc.status_code in (400, 413, 422):
            return _error("invalid_input", message, charged="no")
        if exc.status_code == 404:
            return _error("model_provider_error", message, charged="no")
        return _error("model_provider_error", message, charged="unknown", retryable=True)
    return _answer(response, model, output_schema)


def _safe(exc: Any, key: str | None) -> str:
    text = str(getattr(exc, "message", "") or "")[:200]
    return text.replace(key, "[redacted]") if key else text


def _answer(response: Any, model: Model, schema: dict[str, Any]) -> dict[str, Any]:
    usage = {
        "input_tokens": int(getattr(response.usage, "input_tokens", 0) or 0),
        "output_tokens": int(getattr(response.usage, "output_tokens", 0) or 0),
        "estimated": False,
    }
    if response.stop_reason == "refusal":
        return _error(
            "model_provider_error", "the model declined this request", charged="yes", usage=usage
        )
    if response.stop_reason == "max_tokens":
        return _error(
            "model_provider_error",
            "the model ran out of output tokens before finishing its answer",
            charged="yes",
            usage=usage,
            retryable=True,
        )
    text = "".join(b.text for b in response.content if getattr(b, "type", None) == "text")
    try:
        output = _extract(text, schema)
        Draft202012Validator(schema).validate(output)
    except ValueError:
        return _error(
            "model_provider_error",
            "the model's answer isn't JSON",
            charged="yes",
            usage=usage,
            retryable=True,
        )
    except ValidationError as exc:
        return _error(
            "model_provider_error",
            f"the model's answer doesn't match the output schema: {exc.message}"[:300],
            charged="yes",
            usage=usage,
            retryable=True,
        )
    return {
        "ok": True,
        "output": output,
        "usage": usage,
        "event_id": str(response.id or ""),
        "model_id": model.model_id,
    }


def _extract(text: str, schema: dict[str, Any]) -> Any:
    """The JSON answer in the text. Without structured output a model may still say
    something around it (seen on Sonnet 5.5: a sentence first, or a stray tool call), so
    the first JSON object that matches the schema is the answer. Raises ValueError if
    there is none; the caller validates what it returns, as for any answer."""
    stripped = text.strip()
    try:
        return json.loads(stripped)
    except ValueError:
        pass
    decoder = json.JSONDecoder()
    validator = Draft202012Validator(schema)
    first = None
    for start in (i for i, c in enumerate(stripped) if c == "{"):
        try:
            candidate, _ = decoder.raw_decode(stripped, start)
        except ValueError:
            continue
        if validator.is_valid(candidate):
            return candidate
        first = candidate if first is None else first
    if first is not None:
        return first  # JSON, just not the right shape: the schema error says why
    raise ValueError("no JSON object in the answer")
