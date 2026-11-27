"""OpenAI chat-completions SSE stream -> Anthropic Messages SSE stream (pure).

Blocks never overlap and never receive a delta after their stop. Text that
arrives before any tool call streams live. The first tool call streams live
once its name is known. Later tool calls, and text that arrives after a tool
call began, are buffered and emitted as whole blocks when the message ends
(on ``[DONE]`` or ``close()``), so interleaved parallel tool calls stay valid.
"""

import json
import re
import uuid
from dataclasses import dataclass, field
from typing import Any

from zerolag.proxy.metering import Usage
from zerolag.proxy.openai_compat.response import STOP_REASON, usage_from_openai

_SEPARATOR = re.compile(rb"\r\n\r\n|\n\n|\r\r")
_LINE = re.compile(rb"\r\n|\r|\n")
_UNKNOWN_TOOL = "unknown_tool"
_PROVIDER_ERROR = "The model provider returned an error"


@dataclass
class _Tool:
    id: str | None = None
    name: str | None = None
    pending: list[str] = field(default_factory=list)
    started: bool = False


def _event(name: str, data: dict) -> bytes:
    # ASCII-only JSON: no raw U+2028/U+0085 for a downstream line splitter to tear
    payload = json.dumps({"type": name, **data}, ensure_ascii=True, separators=(",", ":"))
    return f"event: {name}\ndata: {payload}\n\n".encode()


class StreamTranslator:
    def __init__(self, model_id: str) -> None:
        self._model_id = model_id
        self._buffer = b""
        self._started = False
        self._done = False
        self._next_index = 0
        self._open: int | None = None
        self._tools: dict[int, _Tool] = {}
        self._live_tool: int | None = None
        self._late_text: list[str] = []
        self._finish: str | None = None
        self._usage: Usage | None = None
        self.output_chars = 0
        self.errored = False

    @property
    def usage(self) -> Usage | None:
        return self._usage

    @property
    def saw_usage(self) -> bool:
        return self._usage is not None

    @property
    def finished(self) -> bool:
        """The provider ended the message: ``[DONE]``, an error chunk, or a finish_reason."""
        return self._done or self._finish is not None

    def feed(self, chunk: bytes) -> bytes:
        if self._done:
            return b""
        self._buffer += chunk
        out: list[bytes] = []
        while not self._done and (m := _SEPARATOR.search(self._buffer)) is not None:
            block, self._buffer = self._buffer[: m.start()], self._buffer[m.end() :]
            self._handle(block, out)
        return b"".join(out)

    def close(self) -> bytes:
        if self._done:
            return b""
        out: list[bytes] = []
        block, self._buffer = self._buffer, b""
        if block.strip():
            self._handle(block, out)
        if not self._done:
            self._end(out)
        return b"".join(out)

    # -- parsing ---------------------------------------------------------

    def _handle(self, block: bytes, out: list[bytes]) -> None:
        # SSE lines end only at CR/LF; str.splitlines would also split on U+2028 etc.
        data_lines = [
            line[5:].removeprefix(b" ").decode("utf-8", errors="replace")
            for line in _LINE.split(block)
            if line.startswith(b"data:")
        ]
        if not data_lines:
            return
        data = "\n".join(data_lines)
        if data.strip() == "[DONE]":
            self._end(out)
            return
        try:
            payload = json.loads(data)
        except ValueError:
            return
        if not isinstance(payload, dict):
            return
        self._start(out)
        if isinstance(payload.get("error"), dict):
            self._fail(out)
            return
        usage = usage_from_openai(payload.get("usage"))
        if usage is not None:
            self._usage = usage
        choices = payload.get("choices")
        choice = choices[0] if isinstance(choices, list) and choices else None
        if not isinstance(choice, dict):
            return
        delta = choice.get("delta")
        if isinstance(delta, dict):
            text = delta.get("content")
            if isinstance(text, str) and text:
                self._text(text, out)
            calls = delta.get("tool_calls")
            for call in calls if isinstance(calls, list) else []:
                if isinstance(call, dict):
                    self._tool_fragment(call, out)
        finish = choice.get("finish_reason")
        if isinstance(finish, str) and finish:
            self._finish = finish

    # -- content ---------------------------------------------------------

    def _text(self, text: str, out: list[bytes]) -> None:
        if self._tools:
            self._late_text.append(text)
            return
        if self._open is None:
            self._open_block(out, {"type": "text", "text": ""})
        self._delta(out, {"type": "text_delta", "text": text})

    def _tool_fragment(self, call: dict, out: list[bytes]) -> None:
        index = call.get("index")
        index = index if isinstance(index, int) and not isinstance(index, bool) else 0
        tool = self._tools.get(index)
        if tool is None:
            tool = self._tools[index] = _Tool()
            if self._live_tool is None:
                self._live_tool = index
        call_id = call.get("id")
        if tool.id is None and isinstance(call_id, str) and call_id:
            tool.id = call_id
        fn = call.get("function")
        fn = fn if isinstance(fn, dict) else {}
        name = fn.get("name")
        if tool.name is None and isinstance(name, str) and name:
            tool.name = name
        args = fn.get("arguments")
        if isinstance(args, str) and args:
            tool.pending.append(args)
        if index == self._live_tool and tool.name is not None:
            if not tool.started:
                self._close_block(out)
                self._start_tool(tool, out)
            self._flush_args(tool, out)

    def _start_tool(self, tool: _Tool, out: list[bytes]) -> None:
        if tool.id is None:
            tool.id = "toolu_" + uuid.uuid4().hex
        tool.started = True
        self._open_block(
            out,
            {"type": "tool_use", "id": tool.id, "name": tool.name or _UNKNOWN_TOOL, "input": {}},
        )

    def _flush_args(self, tool: _Tool, out: list[bytes]) -> None:
        if tool.pending:
            joined, tool.pending = "".join(tool.pending), []
            self._delta(out, {"type": "input_json_delta", "partial_json": joined})

    # -- events ----------------------------------------------------------

    def _start(self, out: list[bytes]) -> None:
        if self._started:
            return
        self._started = True
        message = {
            "id": "msg_" + uuid.uuid4().hex,
            "type": "message",
            "role": "assistant",
            "model": self._model_id,
            "content": [],
            "stop_reason": None,
            "stop_sequence": None,
            "usage": {"input_tokens": 0, "output_tokens": 0},
        }
        out.append(_event("message_start", {"message": message}))

    def _open_block(self, out: list[bytes], content_block: dict) -> None:
        self._open = self._next_index
        self._next_index += 1
        out.append(
            _event("content_block_start", {"index": self._open, "content_block": content_block})
        )

    def _delta(self, out: list[bytes], delta: dict) -> None:
        self.output_chars += len(delta.get("text") or delta.get("partial_json") or "")
        out.append(_event("content_block_delta", {"index": self._open, "delta": delta}))

    def _close_block(self, out: list[bytes]) -> None:
        if self._open is not None:
            out.append(_event("content_block_stop", {"index": self._open}))
            self._open = None

    def _end(self, out: list[bytes]) -> None:
        self._start(out)
        for tool in self._tools.values():
            if not tool.started:
                self._close_block(out)
                self._start_tool(tool, out)
            self._flush_args(tool, out)
        if self._late_text:
            self._close_block(out)
            self._open_block(out, {"type": "text", "text": ""})
            self._delta(out, {"type": "text_delta", "text": "".join(self._late_text)})
        self._close_block(out)
        if self._tools:
            stop_reason = "tool_use"
        else:
            stop_reason = STOP_REASON.get(self._finish or "", "end_turn")
        out.append(
            _event(
                "message_delta",
                {
                    "delta": {"stop_reason": stop_reason, "stop_sequence": None},
                    "usage": self._anthropic_usage(),
                },
            )
        )
        out.append(_event("message_stop", {}))
        self._done = True

    def _fail(self, out: list[bytes]) -> None:
        """A provider error mid-stream: close the open block, send an error event, stop."""
        self._close_block(out)
        out.append(_event("error", {"error": {"type": "api_error", "message": _PROVIDER_ERROR}}))
        self.errored = True
        self._done = True

    def _anthropic_usage(self) -> dict[str, Any]:
        u = self._usage
        if u is None:
            return {"output_tokens": 0}
        return {
            "input_tokens": u.input_tokens,
            "output_tokens": u.output_tokens,
            "cache_read_input_tokens": u.cache_read_tokens,
            "cache_creation_input_tokens": 0,
        }
