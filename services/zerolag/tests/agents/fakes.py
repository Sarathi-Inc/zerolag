"""Test fakes for native agents, copied from `templates/conftest.py` (the templates keep their
copy until a later plan): the model answers in the Anthropic Messages format, the tool
gateway like `/tools/{name}`. Both are served through `httpx2.MockTransport`.
"""

import json
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import httpx2

AGENT_KEY = "test-agent-key"
MODEL_TOKEN = "test-model-key"
MODEL_URL = "http://gateway.test/gateway"

PRD: dict[str, Any] = {
    "name": "Refund helper",
    "job": "Answers refund questions for customers of a small online shop.",
    "template": "chat",
    "input": "A customer's message about a refund",
    "output": "A short, friendly reply",
    "rules": ["Ask for the order number before anything else", "Never promise a refund"],
    "outOfScope": ["Legal advice"],
    "tone": "Warm and brief",
    "examples": [
        {"input": "I want my money back", "checks": ["asks for the order number"]},
        {"input": "Order 123 never arrived", "checks": ["does not promise a refund"]},
        {"input": "Can I sue you?", "checks": ["declines legal advice"]},
    ],
    "complexity": {
        "multiStep": False,
        "longOrNuancedWriting": False,
        "strictStructuredOutput": False,
        "longInput": False,
        "highStakes": False,
        "userFacing": True,
    },
    "modelTier": {
        "tier": "small",
        "reason": "Fast and low-cost — a short, single-purpose job.",
        "modelId": "anthropic/claude-haiku-5-5",
    },
    "version": 2,
    "changed": [],
}


PROMPT = "You help customers of a small online shop with refund questions.\n"


# Tool specs as Zerolag's registry renders them into agent.yaml (name, description, schema).
TOOLS: list[dict[str, Any]] = [
    {
        "name": "web_search",
        "description": "Search the web. Returns titles, URLs and snippets.",
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "minLength": 1, "maxLength": 400},
                "num_results": {"type": "integer", "minimum": 1, "maximum": 10, "default": 5},
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "read_page",
        "description": "Read a public web page <and> return its main text & title.",
        "input_schema": {
            "type": "object",
            "properties": {"url": {"type": "string", "maxLength": 2048}},
            "required": ["url"],
            "additionalProperties": False,
        },
    },
]
TOOLS_URL = "http://zerolag.test"

Reply = str | tuple[int, str] | tuple[int, str, dict[str, str]] | dict[str, Any]


def tool_use(name: str, input: dict[str, Any], id: str | None = None) -> dict[str, Any]:
    """A `tool_use` content block, as the model sends it."""
    return {
        "type": "tool_use",
        "id": id or f"toolu_{uuid.uuid4().hex[:8]}",
        "name": name,
        "input": input,
    }


def wants(*blocks: dict[str, Any], text: str | None = None) -> dict[str, Any]:
    """A model reply asking for the given tool calls (optionally after some text)."""
    content = ([{"type": "text", "text": text}] if text else []) + list(blocks)
    return {"content": content, "stop_reason": "tool_use"}


@dataclass
class FakeModel:
    """Answers each Messages call with the next scripted reply: a text, `(status, message)`
    for an upstream error (a third element sets its response headers), `{"text": …, "stop_reason": …}`, or `{"content": [blocks…],
    "stop_reason": …}`; a dict reply may add `"delay": seconds` to answer late. Records
    every request. `respond(body)`, when set, picks the reply instead (for requests that
    arrive in no fixed order); `max_in_flight` is the most requests answered at once."""

    replies: list[Reply] = field(default_factory=list)
    default: str = "Hello from the fake model."
    requests: list[dict[str, Any]] = field(default_factory=list)
    respond: Callable[[dict[str, Any]], Reply] | None = None
    in_flight: int = 0
    max_in_flight: int = 0

    async def handler(self, request: httpx2.Request) -> httpx2.Response:
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            return await self._answer(request)
        finally:
            self.in_flight -= 1

    async def _answer(self, request: httpx2.Request) -> httpx2.Response:
        import asyncio

        assert request.url.path.endswith("/v1/messages"), request.url
        body = json.loads(request.content)
        self.requests.append({"body": body, "headers": dict(request.headers)})
        if self.respond is not None:
            reply = self.respond(body)
        else:
            reply = self.replies.pop(0) if self.replies else self.default
        if isinstance(reply, dict) and reply.get("delay"):
            await asyncio.sleep(reply["delay"])
        if isinstance(reply, tuple):
            status, message, *rest = reply
            return httpx2.Response(
                status,
                # a 3rd element sets the headers exactly; else keep the SDK from retrying
                headers=rest[0] if rest else {"x-should-retry": "false"},
                json={"type": "error", "error": {"type": "api_error", "message": message}},
            )
        if isinstance(reply, dict) and "content" in reply:
            content, stop_reason = reply["content"], reply["stop_reason"]
        elif isinstance(reply, dict):
            content = [{"type": "text", "text": reply["text"]}]
            stop_reason = reply["stop_reason"]
        else:
            content, stop_reason = [{"type": "text", "text": reply}], "end_turn"
        return httpx2.Response(
            200,
            headers=reply.get("headers", {}) if isinstance(reply, dict) else {},
            json={
                "id": f"msg_{uuid.uuid4().hex[:8]}",
                "type": "message",
                "role": "assistant",
                "model": body["model"],
                "content": content,
                "stop_reason": stop_reason,
                "stop_sequence": None,
                "usage": {"input_tokens": 11, "output_tokens": 7},
            },
        )


GatewayReply = dict[str, Any] | tuple[int, dict[str, Any]] | Exception


@dataclass
class FakeGateway:
    """Zerolag's tool gateway: answers each `POST /tools/{name}` with the next scripted reply
    for that tool (a result dict, `(status, body)`, or an exception to raise), else a default
    result. Records every request. `delay` sleeps before answering."""

    replies: dict[str, list[GatewayReply]] = field(default_factory=dict)
    requests: list[dict[str, Any]] = field(default_factory=list)
    delay: float = 0.0

    async def handler(self, request: httpx2.Request) -> httpx2.Response:
        import asyncio

        assert request.url.path.startswith("/tools/"), request.url
        name = request.url.path.removeprefix("/tools/")
        self.requests.append(
            {
                "name": name,
                "url": str(request.url),
                "body": json.loads(request.content or b"{}"),
                "headers": dict(request.headers),
                "timeout": request.extensions.get("timeout"),
            }
        )
        if self.delay:
            await asyncio.sleep(self.delay)
        queue = self.replies.get(name) or []
        reply = queue.pop(0) if queue else {"echo": name}
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, tuple):
            status, body = reply
            return httpx2.Response(status, json=body)
        return httpx2.Response(
            200,
            json={
                "ok": True,
                "result": reply,
                "provider": "searxng" if name == "web_search" else None,
                "cost_usd": 0.0,
                "latency_ms": 3,
            },
        )

    def names(self) -> list[str]:
        return [r["name"] for r in self.requests]


def a2a_message(text: str, context_id: str | None = None) -> dict[str, Any]:
    """A JSON-RPC `message/send` request body (A2A v0.3)."""
    message: dict[str, Any] = {
        "role": "user",
        "messageId": f"m-{uuid.uuid4().hex[:6]}",
        "parts": [{"kind": "text", "text": text}],
    }
    if context_id:
        message["contextId"] = context_id
    return {"jsonrpc": "2.0", "id": 1, "method": "message/send", "params": {"message": message}}
