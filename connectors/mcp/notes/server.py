"""Notes: an example custom connector, as an MCP server (ADR 0009 §4, #102).

A small notebook per credential: each API key is its own account. It shows what a
custom connector needs to do and nothing more:

* two tools, `add_note` (a write that takes an idempotency key) and `search_notes`;
* the credential arrives per call: as `Authorization: Bearer <key>` over
  streamable HTTP, or in the `AGENT_BUILDER_CREDENTIAL` environment variable over
  stdio, where the worker starts one process per call;
* failures it expects are `ToolError`s whose message starts with a canonical error
  code (`not_authenticated: ...`, `invalid_input: ...`), which Agent Builder maps;
* no prompts, resources or sampling: Agent Builder doesn't use them.

    python connectors/mcp/notes/server.py --http 127.0.0.1:8765   # streamable HTTP at /mcp
    python connectors/mcp/notes/server.py                         # stdio

Keys are accepted from NOTES_API_KEYS (comma-separated); notes live in memory.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import uuid
from typing import Any

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel

server = MCPServer(name="notes", version="1.0.0", instructions=None)
NOTES: dict[str, dict[str, dict[str, Any]]] = {}  # account -> note id -> note


class Unauthorized(ToolError):
    """Reported as `not_authenticated: ...`: Agent Builder maps a leading canonical code."""


class Added(BaseModel):
    id: str


class Note(BaseModel):
    id: str
    title: str
    body: str


class Found(BaseModel):
    notes: list[Note]


def account(ctx: Context) -> str:
    key = None
    headers = ctx.headers or {}
    auth = headers.get("authorization") or headers.get("Authorization")
    if auth and auth.startswith("Bearer "):
        key = auth.removeprefix("Bearer ")
    elif os.environ.get("AGENT_BUILDER_CREDENTIAL"):
        key = json.loads(os.environ["AGENT_BUILDER_CREDENTIAL"]).get("api_key")
    allowed = {k for k in os.environ.get("NOTES_API_KEYS", "").split(",") if k}
    if not key or key not in allowed:
        raise Unauthorized("not_authenticated: invalid API key")
    return hashlib.sha256(key.encode()).hexdigest()[:16]


@server.tool(
    name="add_note",
    structured_output=True,
    description="Add a note. Repeating an idempotency key adds it once.",
)
def add_note(title: str, body: str, ctx: Context, idempotency_key: str | None = None) -> Added:
    notes = NOTES.setdefault(account(ctx), {})
    if idempotency_key:
        note_id = str(uuid.uuid5(uuid.NAMESPACE_URL, idempotency_key))
    else:
        note_id = str(uuid.uuid4())
    notes.setdefault(note_id, {"id": note_id, "title": title, "body": body})
    return Added(id=note_id)


@server.tool(
    name="search_notes",
    structured_output=True,
    description="Find notes whose title or body contains the text.",
)
def search_notes(query: str, ctx: Context, limit: int = 10) -> Found:
    notes = NOTES.get(account(ctx), {}).values()
    q = query.lower()
    found = [Note(**n) for n in notes if q in n["title"].lower() or q in n["body"].lower()]
    return Found(notes=found[:limit])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="the Notes example MCP connector")
    parser.add_argument("--http", metavar="HOST:PORT", help="serve streamable HTTP at /mcp")
    args = parser.parse_args(argv)
    if args.http:
        import uvicorn

        host, port = args.http.rsplit(":", 1)
        uvicorn.run(server.streamable_http_app(), host=host, port=int(port), log_level="warning")
    else:
        server.run("stdio")
    return 0


if __name__ == "__main__":
    sys.exit(main())
