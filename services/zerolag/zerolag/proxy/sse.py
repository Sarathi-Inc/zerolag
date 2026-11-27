import json
import re

from zerolag.proxy.metering import Usage

_SEPARATOR = re.compile(rb"\r\n\r\n|\n\n|\r\r")
_LINE = re.compile(rb"\r\n|\r|\n")


class UsageAccumulator:
    """Incrementally parses an Anthropic SSE stream, tracking usage and any error event."""

    def __init__(self) -> None:
        self._buffer = b""
        self._fields: dict[str, int] = {}
        self._seen = False
        self.error: dict | None = None

    def feed(self, chunk: bytes) -> None:
        self._buffer += chunk
        while (m := _SEPARATOR.search(self._buffer)) is not None:
            block, self._buffer = self._buffer[: m.start()], self._buffer[m.end() :]
            self._handle(block)

    def close(self) -> None:
        """Process a final buffered event that lacks the trailing blank line."""
        block, self._buffer = self._buffer, b""
        if block.strip():
            self._handle(block)

    @property
    def usage(self) -> Usage:
        return Usage.from_anthropic(self._fields)

    def _merge(self, usage: dict) -> None:
        self._fields.update({k: v for k, v in usage.items() if v is not None})

    def _handle(self, block: bytes) -> None:
        name = None
        data_lines: list[str] = []
        # SSE lines end only at CR/LF; str.splitlines would also split on U+2028 etc.
        for line in _LINE.split(block):
            raw = line.decode("utf-8", errors="replace")
            if raw.startswith("event:"):
                name = raw[6:].strip()
            elif raw.startswith("data:"):
                data_lines.append(raw[5:].removeprefix(" "))
        if not data_lines:
            return
        try:
            payload = json.loads("\n".join(data_lines))
        except ValueError:
            return
        if not isinstance(payload, dict):
            return
        kind = name or payload.get("type")
        if kind == "error":
            self.error = payload
        elif kind == "message_start":
            usage = (payload.get("message") or {}).get("usage")
            if isinstance(usage, dict):
                self._merge(usage)
        elif kind == "message_delta":
            usage = payload.get("usage")
            if isinstance(usage, dict):
                self._merge(usage)
