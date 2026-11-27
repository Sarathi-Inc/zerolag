"""Anthropic Messages request -> OpenAI chat-completions request (pure)."""

import json
from typing import Any

from zerolag.models_catalog.catalog import ModelInfo
from zerolag.models_catalog.routing import Route


class UnsupportedFeature(Exception):
    def __init__(self, feature: str):
        super().__init__(feature)
        self.feature = feature


class BadRequest(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


_REFUSED_TOP_LEVEL = ("container", "mcp_servers", "output_config", "top_k")
_TOP_LEVEL_KEYS = {
    "model", "messages", "max_tokens", "system", "stop_sequences", "stream", "temperature",
    "top_p", "tools", "tool_choice", "thinking", "metadata", "cache_control",
}  # fmt: skip
_TOOL_KEYS = {"name", "description", "input_schema", "type", "cache_control", "strict"}
_THINKING_BLOCKS = {"thinking", "redacted_thinking"}


def to_openai_request(
    body: dict,
    model: ModelInfo,
    route: Route,
    *,
    include_usage: bool = True,
    reasoning_off: bool | None = None,
) -> dict:
    thinking = body.get("thinking")
    if thinking is not None and thinking.get("type") != "disabled":
        raise UnsupportedFeature("thinking")
    for key in _REFUSED_TOP_LEVEL:
        if body.get(key) is not None:
            raise UnsupportedFeature(key)
    tools = body.get("tools") or []
    if any(t.get("type", "custom") != "custom" for t in tools):
        raise UnsupportedFeature("server tools")
    for key in body:
        if key not in _TOP_LEVEL_KEYS:
            raise UnsupportedFeature(key)
    for tool in tools:
        for key in tool:
            if key not in _TOOL_KEYS:
                raise UnsupportedFeature(key)
        if tool.get("strict") and route.provider.name != "openai":
            raise UnsupportedFeature("strict tools")
    choice = body.get("tool_choice")
    if not tools and choice and choice.get("type") in ("any", "tool"):
        raise BadRequest("tool_choice requires tools")

    max_tokens = body.get("max_tokens")
    if max_tokens is not None and max_tokens > model.max_output:
        raise BadRequest(f"max_tokens exceeds this model's limit of {model.max_output}")

    messages: list[dict] = []
    system = _system_text(body.get("system"))
    if system:
        messages.append({"role": "system", "content": system})
    for msg in body.get("messages", []):
        if msg["role"] == "assistant":
            messages.append(_assistant(msg["content"]))
        else:
            messages.extend(_user(msg["content"], model))

    out: dict[str, Any] = {"model": route.api_model, "messages": messages}
    if max_tokens is not None:
        field = "max_completion_tokens" if route.provider.name == "openai" else "max_tokens"
        out[field] = max_tokens
    if body.get("stop_sequences"):
        out["stop"] = body["stop_sequences"]
    for key in ("temperature", "top_p"):
        if body.get(key) is not None:
            out[key] = body[key]
    if body.get("stream"):
        out["stream"] = True
        if include_usage:
            out["stream_options"] = {"include_usage": True}
    if tools:
        out["tools"] = [_tool(t, route) for t in tools]
        choice = body.get("tool_choice")
        if choice:
            mapped = _tool_choice(choice)
            if mapped is not None:
                out["tool_choice"] = mapped
            if choice.get("disable_parallel_tool_use"):
                out["parallel_tool_calls"] = False
    if reasoning_off is None:
        # OpenAI: always off. Tools reject reasoning, and without tools hidden reasoning can
        # spend all of max_completion_tokens and leave the reply empty.
        reasoning_off = route.provider.name == "openai"
    if reasoning_off:
        out["reasoning_effort"] = "none"
    return out


def _system_text(system: Any) -> str:
    if not system:
        return ""
    if isinstance(system, str):
        return system
    return "\n".join(_text_of(b) for b in system)


def _text_of(block: dict) -> str:
    if block.get("citations"):
        raise UnsupportedFeature("citations")
    if block.get("type") != "text":
        raise BadRequest(f"unsupported content block type '{block.get('type')}'")
    return block["text"]


def _check_block(block: dict) -> str:
    kind = block.get("type")
    if kind == "document":
        raise UnsupportedFeature("document")
    if kind in _THINKING_BLOCKS:
        raise UnsupportedFeature("thinking blocks")
    if block.get("citations"):
        raise UnsupportedFeature("citations")
    return kind


def _image_part(block: dict, model: ModelInfo) -> dict:
    if not model.supports_vision:
        raise BadRequest(f"images are not supported for model '{model.id}'")
    source = block.get("source", {})
    if source.get("type") == "base64":
        url = f"data:{source['media_type']};base64,{source['data']}"
    elif source.get("type") == "url":
        url = source["url"]
    else:
        raise BadRequest(f"unsupported image source type '{source.get('type')}'")
    return {"type": "image_url", "image_url": {"url": url}}


def _user(content: Any, model: ModelInfo) -> list[dict]:
    if isinstance(content, str):
        return [{"role": "user", "content": content}]
    out: list[dict] = []
    parts: list[dict] = []

    def flush() -> None:
        if not parts:
            return
        if any(p["type"] == "image_url" for p in parts):
            out.append({"role": "user", "content": list(parts)})
        else:
            out.append({"role": "user", "content": "\n".join(p["text"] for p in parts)})
        parts.clear()

    for block in content:
        kind = _check_block(block)
        if kind == "tool_result":
            flush()
            out.append(_tool_result(block))
        elif kind == "text":
            parts.append({"type": "text", "text": block["text"]})
        elif kind == "image":
            parts.append(_image_part(block, model))
        else:
            raise BadRequest(f"unsupported content block type '{kind}'")
    flush()
    return out


def _tool_result(block: dict) -> dict:
    content = block.get("content")
    if isinstance(content, list):
        for inner in content:
            _check_block(inner)
            if inner.get("type") == "image":
                raise UnsupportedFeature("images in tool results")
        text = "\n".join(_text_of(inner) for inner in content)
    else:
        text = content or ""
    if block.get("is_error"):
        text = f"Error: {text}"
    return {"role": "tool", "tool_call_id": block["tool_use_id"], "content": text}


def _assistant(content: Any) -> dict:
    if isinstance(content, str):
        return {"role": "assistant", "content": content}
    texts: list[str] = []
    calls: list[dict] = []
    for block in content:
        kind = _check_block(block)
        if kind == "text":
            texts.append(block["text"])
        elif kind == "tool_use":
            calls.append(
                {
                    "id": block["id"],
                    "type": "function",
                    "function": {"name": block["name"], "arguments": json.dumps(block["input"])},
                }
            )
        else:
            raise BadRequest(f"unsupported content block type '{kind}'")
    text = "\n".join(texts)
    msg: dict[str, Any] = {"role": "assistant", "content": text or (None if calls else "")}
    if calls:
        msg["tool_calls"] = calls
    return msg


def _tool(tool: dict, route: Route) -> dict:
    fn: dict[str, Any] = {"name": tool["name"]}
    if tool.get("description"):
        fn["description"] = tool["description"]
    fn["parameters"] = tool.get("input_schema") or {"type": "object", "properties": {}}
    if tool.get("strict") and route.provider.name == "openai":
        fn["strict"] = True
    return {"type": "function", "function": fn}


def _tool_choice(choice: dict) -> str | dict | None:
    kind = choice.get("type")
    if kind == "auto":
        return "auto"
    if kind == "any":
        return "required"
    if kind == "none":
        return "none"
    if kind == "tool":
        return {"type": "function", "function": {"name": choice["name"]}}
    raise BadRequest(f"unsupported tool_choice type '{kind}'")
