"""OpenAI chat-completions reply -> Anthropic message, usage and errors (pure)."""

import json
import uuid
from typing import Any

from zerolag.proxy.metering import Usage

STOP_REASON: dict[str, str] = {
    "stop": "end_turn",
    "length": "max_tokens",
    "tool_calls": "tool_use",
    "function_call": "tool_use",
    "content_filter": "end_turn",
}

_UNREADABLE = "The model provider returned an error"
_REJECTED_CREDENTIALS = "The model provider rejected zerolag's credentials"


def _is_count(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _count(value: Any) -> int:
    return value if _is_count(value) else 0


def usage_from_openai(u: dict | None) -> Usage | None:
    """Anthropic-keyed usage, or None when the provider gave no usable token counts."""
    if not u or not isinstance(u, dict):
        return None
    if not (_is_count(u.get("prompt_tokens")) or _is_count(u.get("completion_tokens"))):
        return None
    prompt = max(_count(u.get("prompt_tokens")), 0)
    details = u.get("prompt_tokens_details")
    cached = _count(details.get("cached_tokens")) if isinstance(details, dict) else 0
    if not cached:
        cached = _count(u.get("prompt_cache_hit_tokens"))
    cached = min(max(cached, 0), prompt)
    return Usage(
        input_tokens=prompt - cached,
        output_tokens=max(_count(u.get("completion_tokens")), 0),
        cache_read_tokens=cached,
    )


def _tool_input(arguments: Any) -> dict:
    if isinstance(arguments, dict):
        return arguments
    try:
        parsed = json.loads(arguments)
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def from_openai_response(data: dict, model_id: str) -> tuple[dict, Usage | None]:
    if not isinstance(data, dict):
        raise ValueError("provider reply is not a JSON object")  # noqa: TRY004
    usage = usage_from_openai(data.get("usage"))
    content: list[dict] = []
    finish = None
    has_tool_calls = False
    choices = data.get("choices")
    choice = choices[0] if isinstance(choices, list) and choices else None
    if isinstance(choice, dict):
        finish = choice.get("finish_reason")
        message = choice.get("message")
        if isinstance(message, dict):
            text = message.get("content")
            if isinstance(text, str) and text:
                content.append({"type": "text", "text": text})
            for call in message.get("tool_calls") or []:
                if not isinstance(call, dict):
                    continue
                fn = call.get("function")
                fn = fn if isinstance(fn, dict) else {}
                has_tool_calls = True
                content.append(
                    {
                        "type": "tool_use",
                        "id": call.get("id") or "toolu_" + uuid.uuid4().hex,
                        "name": fn.get("name") or "",
                        "input": _tool_input(fn.get("arguments")),
                    }
                )
    stop_reason = "tool_use" if has_tool_calls else STOP_REASON.get(finish, "end_turn")
    u = usage or Usage()
    return (
        {
            "id": "msg_" + uuid.uuid4().hex,
            "type": "message",
            "role": "assistant",
            "model": model_id,
            "content": content,
            "stop_reason": stop_reason,
            "stop_sequence": None,
            "usage": {
                "input_tokens": u.input_tokens,
                "output_tokens": u.output_tokens,
                "cache_read_input_tokens": u.cache_read_tokens,
                "cache_creation_input_tokens": 0,
            },
        },
        usage,
    )


def _provider_message(body: bytes) -> str:
    try:
        error = json.loads(body).get("error")
        message = error.get("message") if isinstance(error, dict) else None
    except (ValueError, AttributeError):
        return _UNREADABLE
    return message if isinstance(message, str) and message else _UNREADABLE


def error_from_openai(status: int, body: bytes) -> tuple[int, str, str]:
    if status in (401, 403):
        return 502, "api_error", _REJECTED_CREDENTIALS
    message = _provider_message(body)
    if status == 404:
        return 404, "not_found_error", message
    if status == 429:
        return 429, "rate_limit_error", message
    if 400 <= status < 500:
        return status, "invalid_request_error", message
    return status, "api_error", message
