"""A chat reply's text, relayed as the model writes it (ADR 0020 §6, #251).

`StreamNotifier.send` puts each piece on the conversation's PostgreSQL channel with
`pg_notify`: delivered to whoever listens (the gateway, relaying to the person over
SSE), and never stored. Called from the model call's thread, it hands each piece to the
worker's event loop and waits for it, so pieces arrive in order. Best effort: a piece
that can't be sent is dropped, never the reply, which is the run's output.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

log = logging.getLogger(__name__)

MAX_PAYLOAD = 7000  # PostgreSQL's limit is 8000 bytes, by default


def pieces(event: dict[str, Any]) -> list[str]:
    """The event as payloads that fit, a long piece of text split across several."""
    text = event.get("text")
    if not isinstance(text, str) or len(json.dumps(event).encode()) <= MAX_PAYLOAD:
        return [json.dumps(event)]
    out, size = [], MAX_PAYLOAD // 8  # characters: at most 4 bytes each, escaped up to 6
    for i in range(0, len(text), size):
        out.append(json.dumps({**event, "text": text[i : i + size]}))
    return out


class StreamNotifier:
    def __init__(self, db: Any, loop: asyncio.AbstractEventLoop | None = None) -> None:
        self.db = db
        self.loop = loop or asyncio.get_event_loop()

    def send(self, channel: str, event: dict[str, Any]) -> None:
        for payload in pieces(event):
            future = asyncio.run_coroutine_threadsafe(self._notify(channel, payload), self.loop)
            try:
                future.result(timeout=2)
            except Exception as exc:
                log.warning("a reply's piece wasn't relayed: %s", type(exc).__name__)
                return

    async def _notify(self, channel: str, payload: str) -> None:
        async with self.db.pool.acquire() as conn:
            await conn.execute("SELECT pg_notify($1, $2)", channel, payload)
