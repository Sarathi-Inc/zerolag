"""Malware scanning with ClamAV, before any parser sees a file (ADR 0008 §3).

`ClamdScanner` streams the file to `clamd` with its `INSTREAM` command over
TCP (stdlib only). ClamAV runs as a separate, unmodified service.
"""

from __future__ import annotations

import asyncio
import struct
from dataclasses import dataclass
from typing import Protocol


class ScannerUnavailable(Exception):
    """The scanner couldn't be reached or didn't answer. The file stays unscanned."""


@dataclass(frozen=True)
class ScanResult:
    clean: bool
    signature: str | None = None  # what was found, when not clean


class Scanner(Protocol):
    async def scan(self, data: bytes) -> ScanResult: ...


class ClamdScanner:
    def __init__(
        self, host: str = "127.0.0.1", port: int = 3310, *, timeout: float = 120.0
    ) -> None:
        self.host, self.port, self.timeout = host, port, timeout
        self.chunk_size = 64 * 1024

    async def scan(self, data: bytes) -> ScanResult:
        try:
            return await asyncio.wait_for(self._scan(data), self.timeout)
        except (OSError, TimeoutError, asyncio.IncompleteReadError) as exc:
            raise ScannerUnavailable(f"clamd at {self.host}:{self.port}: {exc!r}") from None

    async def _scan(self, data: bytes) -> ScanResult:
        reader, writer = await asyncio.open_connection(self.host, self.port)
        try:
            writer.write(b"zINSTREAM\0")
            for start in range(0, len(data), self.chunk_size):
                piece = data[start : start + self.chunk_size]
                writer.write(struct.pack("!I", len(piece)) + piece)
                await writer.drain()
            writer.write(struct.pack("!I", 0))
            await writer.drain()
            reply = (await reader.readuntil(b"\0")).rstrip(b"\0").decode(errors="replace")
        finally:
            writer.close()
        return parse_reply(reply)


def parse_reply(reply: str) -> ScanResult:
    """`stream: OK`, `stream: <signature> FOUND`, or an error."""
    body = reply.removeprefix("stream:").strip()
    if body == "OK":
        return ScanResult(clean=True)
    if body.endswith(" FOUND"):
        return ScanResult(clean=False, signature=body.removesuffix(" FOUND").strip())
    raise ScannerUnavailable(f"clamd answered {reply!r}")  # e.g. size limit exceeded


class FakeScanner:
    """For tests: files containing a marker are infected; `unavailable` fails N scans first."""

    def __init__(self, *, marker: bytes = b"EICAR", unavailable: int = 0) -> None:
        self.marker, self.unavailable, self.scanned = marker, unavailable, 0

    async def scan(self, data: bytes) -> ScanResult:
        if self.unavailable > 0:
            self.unavailable -= 1
            raise ScannerUnavailable("scanner is down (fake)")
        self.scanned += 1
        if self.marker in data:
            return ScanResult(clean=False, signature="Fake-Test-Signature")
        return ScanResult(clean=True)
