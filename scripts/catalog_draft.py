"""Draft a connector catalog entry for review (#217).

    # an MCP server: over streamable HTTP, or a command started over stdio
    uv run python scripts/catalog_draft.py mcp --id notes --title Notes --url https://notes.internal/mcp
    uv run python scripts/catalog_draft.py mcp --id notes --title Notes \\
        --command "python connectors/mcp/notes/server.py"

    # an Activepieces piece, once built (connectors/pieces/README.md: steps 1-2)
    uv run python scripts/catalog_draft.py piece resend [--only send_email,get_email_status]

It reads what the source says about itself (an MCP server's tools/list; a built piece's
actions, props and auth) and writes connectors/drafts/<id>/<version>.yaml: a draft with
what to review listed at its top (agent_spec.drafting). Nothing reads that directory.
An entry becomes usable only when a person has reviewed it and moved it into
connectors/catalog/, as for every entry (ADR 0009 §1).

If the MCP server needs a credential to list its tools, put it in MCP_DRAFT_TOKEN (sent
as a bearer token, or given to a stdio server as its API key). It's never a flag, so it
stays out of shell history.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

from agent_spec.drafting import (
    DraftError,
    check,
    draft_from_mcp,
    draft_from_piece,
    identifier,
    render,
)

ROOT = Path(__file__).resolve().parents[1]
DRAFTS = ROOT / "connectors" / "drafts"
CATALOG = ROOT / "connectors" / "catalog"
LOCK = ROOT / "connectors" / "pieces.lock"
PIECES = ROOT / "runtime" / "piece-runtime" / "pieces"
RUNNER = ROOT / "runtime" / "piece-runtime" / "src" / "conformance.js"


def mcp_tools(args: argparse.Namespace) -> tuple[list[dict], str]:
    from agent_mcp_host.session import McpServer, list_tools

    token = os.environ.get("MCP_DRAFT_TOKEN")
    secret = {"type": "api_key", "api_key": token} if token else {"type": "none"}
    if args.url:
        server = McpServer("http", url=args.url)
        where = args.url
    else:
        server = McpServer("stdio", command=tuple(shlex.split(args.command)), cwd=str(ROOT))
        where = f"`{args.command}`"
    return asyncio.run(list_tools(server, secret)), where


def piece_description(name: str) -> tuple[dict, str]:
    lock = json.loads(LOCK.read_text())["pieces"]
    if name not in lock:
        raise DraftError(f"{name} isn't in connectors/pieces.lock: adopt and build it first")
    if not (PIECES / lock[name]["bundle"]).exists():
        raise DraftError(f"{name} isn't built: run scripts/build_pieces.py")
    job = {"lock": str(LOCK), "dir": str(PIECES), "jobs": [{"piece": name, "mode": "describe"}]}
    done = subprocess.run(  # noqa: S603 - our own runner, a fixed command
        ["node", str(RUNNER)],  # noqa: S607 - node from PATH, as the piece tests run it
        input=json.dumps(job),
        capture_output=True,
        text=True,
        timeout=120,
        check=True,
    )
    [result] = json.loads(done.stdout)
    if not result.get("ok"):
        raise DraftError(f"the piece didn't load: {result.get('error')}")
    return result["description"], lock[name]["package"]


def write(entry: dict, notes: list[str], drafted_from: str, out: Path, force: bool) -> Path:
    check(entry)
    path = out / entry["connector_id"] / f"{entry['version']}.yaml"
    if path.resolve().is_relative_to(CATALOG.resolve()):
        raise DraftError("drafts never go into connectors/catalog: a person moves them there")
    if path.exists() and not force:
        raise DraftError(f"{path} exists (--force replaces it)")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render(entry, notes, drafted_from=drafted_from))
    return path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", type=Path, default=DRAFTS, help="default: connectors/drafts")
    parser.add_argument("--version", default="1.0.0", help="the catalog version to draft")
    parser.add_argument("--force", action="store_true", help="replace an existing draft")
    kinds = parser.add_subparsers(dest="kind", required=True)
    mcp = kinds.add_parser("mcp", help="from an MCP server's tools")
    mcp.add_argument("--id", required=True, help="the connector ID, e.g. notes")
    mcp.add_argument("--title", required=True)
    mcp.add_argument("--source", help="the server's name for the catalog (default: --id)")
    mcp.add_argument("--auth", default="api_key", choices=["api_key", "oauth2", "basic", "none"])
    where = mcp.add_mutually_exclusive_group(required=True)
    where.add_argument("--url", help="its streamable HTTP endpoint")
    where.add_argument("--command", help="a command that starts it over stdio")
    piece = kinds.add_parser("piece", help="from a built Activepieces piece")
    piece.add_argument("name", help="its name in connectors/pieces.lock, e.g. resend")
    piece.add_argument("--id", help="the connector ID (default: the piece's name)")
    piece.add_argument("--only", help="the piece's actions to draft, comma-separated")
    args = parser.parse_args(argv)

    try:
        if args.kind == "mcp":
            tools, source = mcp_tools(args)
            entry, notes = draft_from_mcp(
                tools,
                connector_id=identifier(args.id),
                title=args.title,
                source=args.source or identifier(args.id),
                auth=args.auth,
                version=args.version,
            )
            drafted_from = f"the MCP server at {source}"
        else:
            described, package = piece_description(args.name)
            entry, notes = draft_from_piece(
                described,
                connector_id=identifier(args.id or args.name),
                package=package,
                version=args.version,
                only=[a.strip() for a in args.only.split(",")] if args.only else None,
            )
            drafted_from = f"the piece {package}"
        path = write(entry, notes, drafted_from, args.out, args.force)
    except DraftError as exc:
        print(f"can't draft: {exc}", file=sys.stderr)
        return 1
    shown = path.relative_to(ROOT) if path.is_relative_to(ROOT) else path
    print(f"wrote {shown}: {len(entry['actions'])} actions, {len(notes)} points to review")
    return 0


if __name__ == "__main__":
    sys.exit(main())
