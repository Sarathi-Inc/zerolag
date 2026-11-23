"""Draft a catalog entry from an MCP server's tools or an Activepieces piece (#217).

A draft is a starting point for the review every catalog entry gets (ADR 0009 §1), never
an entry to use as it is. So it's written outside the catalog (`connectors/drafts/`),
leans the safe way where the source is silent or vague, and lists what a person must
check, as comments at its top:

- **Writes:** an action counts as a write unless its source says it only reads (MCP's
  `readOnlyHint`, a piece's `READ` classification). Every write requires approval.
- **Idempotency:** never claimed. The catalog's `idempotent` means the provider honours
  our idempotency key, which no annotation says.
- **Inputs:** closed (`additionalProperties: false`), strings and lists bounded.
  Props the platform can't pass (files, dynamic forms) are left out, and said so.
- **A piece's egress hosts are left empty:** its metadata doesn't name the API's hosts.
  The catalog refuses a piece without them, so it can't be used before someone reads
  the piece's source and lists them.
- **Scopes:** all the piece asks for, flagged to narrow to what the actions need.

`draft_from_mcp` and `draft_from_piece` return `(entry, notes)`: the entry as the YAML's
data, and the review notes. `render` writes both as one YAML document.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

import yaml

VERBS = {
    "add", "append", "archive", "cancel", "check", "close", "comment", "copy", "count",
    "create", "delete", "download", "draft", "export", "fetch", "find", "get", "import",
    "invite", "list", "lookup", "mark", "merge", "move", "post", "publish", "purge", "read",
    "remove", "rename", "reply", "request", "reschedule", "run", "schedule", "search", "send",
    "set", "share", "start", "stop", "submit", "unlock", "update", "upload", "upsert", "verify",
}  # fmt: skip
SHORT_TEXT_MAX, LONG_TEXT_MAX, LIST_MAX = 1000, 100_000, 100
READS = {"READ", "SEARCH"}  # a piece's classifications of actions that only read


class DraftError(ValueError):
    """The source can't be drafted from: the message says why."""


def identifier(text: str) -> str:
    """A lowercase identifier: `Send Email` and `send-email` become `send_email`."""
    out = re.sub(r"[^a-z0-9]+", "_", text.strip().lower()).strip("_")
    if not out or not out[0].isalpha():
        out = f"a_{out}" if out else "action"
    return out[:63]


def action_name(binding: str) -> str:
    """Our naming, `<things>.<verb>`, guessed from the source's: `send_email` becomes
    `email.send` (`email` may want to be `emails`: the notes say to check)."""
    words = identifier(binding).split("_")
    if len(words) > 1 and words[0] in VERBS:
        return f"{'_'.join(words[1:])}.{words[0]}"
    return "_".join(words)


def _unique(names: Iterable[str]) -> list[str]:
    seen: dict[str, int] = {}
    out = []
    for name in names:
        n = seen.get(name, 0)
        seen[name] = n + 1
        out.append(name if n == 0 else f"{name}_{n + 1}")
    return out


# --- MCP ---------------------------------------------------------------------------------


def draft_from_mcp(
    tools: list[dict[str, Any]],
    *,
    connector_id: str,
    title: str,
    source: str,
    auth: str = "api_key",
    version: str = "1.0.0",
    description: str = "",
) -> tuple[dict[str, Any], list[str]]:
    """From an MCP server's `tools/list` (each tool as the protocol's JSON)."""
    if not tools:
        raise DraftError("the server lists no tools")
    notes = [
        f"auth is {auth}: check how the server authenticates callers"
        + (" (an OAuth MCP server needs oauth2 settings)" if auth != "oauth2" else ""),
        "every write requires approval: drop it only for writes a person needn't see first",
        "inputs are closed (additionalProperties: false): check nothing a tool needs is lost",
        "keep only the tools agents need",
        "action names are guessed as <things>.<verb> from the tools': check each reads well",
    ]
    actions: dict[str, Any] = {}
    names = _unique(action_name(t["name"]) for t in tools)
    for tool, name in zip(tools, names, strict=True):
        hints = tool.get("annotations") or {}
        said = (tool.get("description") or tool.get("title") or "").strip()
        reads = hints.get("readOnlyHint") is True
        action: dict[str, Any] = {
            "description": said or f"The server's {tool['name']} tool.",
            "binding": tool["name"],
            "writes": not reads,
        }
        about = []
        if not said:
            about.append("the tool has no description: write one")
        if "readOnlyHint" not in hints:
            about.append("no readOnlyHint: drafted as a write; change it only if it can't")
        if not reads:
            action["requires_approval"] = True
            if hints.get("destructiveHint") is False:
                about.append("destructiveHint: false: approval may not be needed")
        if hints.get("idempotentHint"):
            about.append(
                "idempotentHint: repeating the same call has no further effect; set "
                "idempotent only if the tool takes and honours an idempotency key"
            )
        schema, _ = _closed(tool.get("inputSchema") or {"type": "object"})
        about += _unbounded(schema)
        action["input_schema"] = schema
        output = tool.get("outputSchema")
        if output:
            action["output_schema"] = output
        else:
            about.append("the tool declares no outputSchema: describe what it returns")
        actions[name] = action
        notes += [f"{name}: {a}" for a in about]
    entry = {
        "connector_id": connector_id,
        "version": version,
        "kind": "mcp",
        "title": title,
        "description": description or f"Tools of the {title} MCP server.",
        "auth": auth,
        "source": source,
        "actions": actions,
    }
    return entry, notes


def _closed(schema: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    schema = dict(schema)
    if schema.get("type") == "object" and "additionalProperties" not in schema:
        schema["additionalProperties"] = False
        return schema, True
    return schema, False


def _unbounded(schema: dict[str, Any], path: str = "") -> list[str]:
    """Strings without maxLength and arrays without maxItems, anywhere in the schema."""
    found = []
    kind = schema.get("type")
    where = path or "input"
    if kind == "string" and "maxLength" not in schema and "enum" not in schema:
        found.append(f"{where}: a string with no maxLength")
    if kind == "array":
        if "maxItems" not in schema:
            found.append(f"{where}: a list with no maxItems")
        if isinstance(schema.get("items"), dict):
            found += _unbounded(schema["items"], f"{where}[]")
    for key, sub in (schema.get("properties") or {}).items():
        if isinstance(sub, dict):
            found += _unbounded(sub, f"{path}.{key}" if path else key)
    return found


# --- Activepieces pieces -----------------------------------------------------------------

_TEXT = {
    "SHORT_TEXT": SHORT_TEXT_MAX,
    "LONG_TEXT": LONG_TEXT_MAX,
    "RICH_TEXT": LONG_TEXT_MAX,
    "SECRET_TEXT": SHORT_TEXT_MAX,
}
_SKIPPED = {
    "FILE": "a file: the platform passes no files to connectors yet",
    "DYNAMIC": "a form built at run time: model it by hand if it's needed",
    "MARKDOWN": None,  # text shown to a person filling the form: not an input
}


def _prop_schema(prop: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
    """A piece prop as JSON Schema, or why it's left out."""
    kind = prop.get("type")
    said = prop.get("description") or prop.get("displayName")
    schema: dict[str, Any]
    if kind in _TEXT:
        schema = {"type": "string", "maxLength": _TEXT[kind]}
    elif kind == "NUMBER":
        schema = {"type": "number"}
    elif kind == "CHECKBOX":
        schema = {"type": "boolean"}
    elif kind == "DATE_TIME":
        schema = {"type": "string", "format": "date-time", "maxLength": 64}
    elif kind == "ARRAY":
        schema = {
            "type": "array",
            "maxItems": LIST_MAX,
            "items": {"type": "string", "maxLength": SHORT_TEXT_MAX},
        }
    elif kind in ("OBJECT", "JSON"):
        schema = {"type": "object"}
    elif kind in ("STATIC_DROPDOWN", "STATIC_MULTI_SELECT_DROPDOWN") and prop.get("options"):
        values = [o["value"] for o in prop["options"]]
        one: dict[str, Any] = {"enum": values}
        schema = (
            one
            if kind == "STATIC_DROPDOWN"
            else {"type": "array", "maxItems": len(values), "uniqueItems": True, "items": one}
        )
    elif kind in ("DROPDOWN", "MULTI_SELECT_DROPDOWN"):
        # Options come from the provider at run time: the ID the provider expects.
        item = {"type": "string", "maxLength": SHORT_TEXT_MAX}
        schema = item if kind == "DROPDOWN" else {
            "type": "array", "maxItems": LIST_MAX, "items": item
        }  # fmt: skip
    elif kind in _SKIPPED:
        return None, _SKIPPED[kind]
    else:
        return None, f"a {kind} prop: not drafted, model it by hand if it's needed"
    if said:
        schema = {"description": said, **schema}
    return schema, None


def _output_schema(fields: list[dict[str, Any]]) -> dict[str, Any]:
    """The shape the piece's output fields point into (`value` is a path, or the key)."""
    root: dict[str, Any] = {"type": "object", "properties": {}}
    for field in fields:
        path = [p for p in str(field.get("value") or field["key"]).split(".") if p]
        node = root
        for part in path[:-1]:
            node = node["properties"].setdefault(part, {"type": "object", "properties": {}})
        if not path:
            continue
        leaf: dict[str, Any] = {}
        if field.get("format") == "boolean":
            leaf["type"] = "boolean"
        if field.get("list"):
            leaf["type"] = "array"
        if field.get("label") or field.get("description"):
            leaf["description"] = field.get("description") or field["label"]
        node["properties"].setdefault(path[-1], leaf)
    return root


def draft_from_piece(
    described: dict[str, Any],
    *,
    connector_id: str,
    package: str,
    version: str = "1.0.0",
    only: Iterable[str] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """From the piece runtime's `describe` of a built piece (runtime/piece-runtime).
    `only`: the piece's action names to draft (default: all of them)."""
    only = set(only) if only is not None else None
    if not described.get("actions"):
        raise DraftError("the piece has no actions")
    title = described.get("displayName") or connector_id
    notes = [
        "egress is empty on purpose: read the piece's source and list the API hosts it calls "
        "(the catalog refuses a piece without them)",
        "keep only the actions agents need, and add conformance cases for each one "
        "(connectors/pieces/README.md)",
        "action names are guessed as <things>.<verb> from the piece's: check each reads well",
        "every write requires approval: drop it only for writes a person needn't see first",
        "output schemas come from the piece's display fields: confirm each with a "
        "conformance case, and mark what's always there as required",
        "inputs are closed and bounded with generous limits: tighten them to what the "
        "provider accepts, and add a pattern to any input the piece puts in a URL path",
    ]
    entry: dict[str, Any] = {
        "connector_id": connector_id,
        "version": version,
        "kind": "piece",
        "title": title,
        "description": described.get("description") or f"{title}, from {package}.",
    }
    auths = [a for a in described.get("authDetails") or [] if a]
    auth = next((a for a in auths if a["type"] in ("OAUTH2", "SECRET_TEXT", "BASIC_AUTH")), None)
    if auth is None and auths:
        notes.append(
            f"the piece's auth ({', '.join(a['type'] for a in auths)}) isn't one we support: "
            "drafted as api_key, decide how it connects"
        )
        entry["auth"] = "api_key"
    elif auth is None:
        entry["auth"] = "none"
    elif auth["type"] == "OAUTH2":
        entry["auth"] = "oauth2"
        entry["scopes"] = list(auth["scope"])
        oauth: dict[str, Any] = {
            "authorization_url": auth["authUrl"],
            "token_url": auth["tokenUrl"],
        }
        if auth.get("pkce") is False:
            oauth["pkce"] = False
            notes.append("the piece turns PKCE off: check the provider really lacks it")
        entry["oauth2"] = oauth
        notes.append(
            "scopes are all the piece asks for: keep only what the actions you keep need, "
            "and give each action its own scopes"
        )
        notes.append("oauth2: check the token endpoint's auth method, and any params "
                     "(e.g. Google's access_type: offline) a refresh token needs")  # fmt: skip
    else:
        entry["auth"] = "api_key" if auth["type"] == "SECRET_TEXT" else "basic"
    entry["source"] = package
    entry["egress"] = []
    actions: dict[str, Any] = {}
    chosen = described["actions"]
    if only is not None:
        unknown = sorted(set(only) - {a["name"] for a in chosen})
        if unknown:
            raise DraftError(f"the piece has no actions {unknown}")
        chosen = [a for a in chosen if a["name"] in only]
    names = _unique(action_name(a["name"]) for a in chosen)
    for piece_action, name in zip(chosen, names, strict=True):
        about = []
        kind = piece_action.get("classification")
        writes = kind not in READS
        if kind not in READS | {"WRITE", "DESTRUCTIVE"}:
            about.append(f"the piece classifies it as {kind}: drafted as a write")
        if kind == "DESTRUCTIVE":
            about.append("the piece marks it destructive: think twice before keeping it")
        properties: dict[str, Any] = {}
        required = []
        for prop_name, prop in (piece_action.get("props") or {}).items():
            schema, why = _prop_schema(prop)
            if schema is None:
                if why:
                    about.append(f"{prop_name} left out: {why}")
                    if prop.get("required"):
                        about.append(f"{prop_name} is required by the piece: the action "
                                     "can't run without it")  # fmt: skip
                continue
            properties[prop_name] = schema
            if prop.get("required"):
                required.append(prop_name)
        input_schema: dict[str, Any] = {"type": "object"}
        if required:
            input_schema["required"] = required
        input_schema["properties"] = properties
        input_schema["additionalProperties"] = False
        action: dict[str, Any] = {
            "description": piece_action.get("description")
            or piece_action.get("displayName")
            or f"The piece's {piece_action['name']} action.",
            "binding": piece_action["name"],
            "writes": writes,
        }
        if writes:
            action["requires_approval"] = True
        if piece_action.get("idempotent") and writes:
            keys = [p for p in properties if "idempotency" in p]
            about.append(
                "the piece says it's idempotent"
                + (f": if {keys[0]} carries our key, set idempotent and idempotency_prop"
                   if keys else ": set idempotent only if it honours an idempotency key")
            )  # fmt: skip
        action["rate_limit"] = "standard"
        action["input_schema"] = input_schema
        if piece_action.get("outputFields"):
            action["output_schema"] = _output_schema(piece_action["outputFields"])
        else:
            about.append("the piece describes no output: write the output schema")
        actions[name] = action
        notes += [f"{name}: {a}" for a in about]
    entry["actions"] = actions
    return entry, notes


# --- writing it out ----------------------------------------------------------------------


def check(entry: dict[str, Any]) -> None:
    """The draft is a valid entry once a person fills in what's left out on purpose (a
    piece's egress hosts). Raises DraftError with the validator's message."""
    from pydantic import ValidationError

    from .catalog import CatalogEntry

    candidate = dict(entry)
    if candidate.get("kind") == "piece" and not candidate.get("egress"):
        candidate["egress"] = ["api.example.com"]  # for this check only
    try:
        CatalogEntry.model_validate(candidate)
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(p) for p in first["loc"]) or "entry"
        raise DraftError(f"the draft isn't a valid entry: {where}: {first['msg']}") from None


def render(entry: dict[str, Any], notes: list[str], *, drafted_from: str) -> str:
    header = [
        f"# DRAFT of a catalog entry, from {drafted_from} (scripts/catalog_draft.py, #217).",
        "# Not reviewed. Before moving it to connectors/catalog/, a person checks every",
        "# point below, edits the entry, and deletes these comments.",
        "#",
        *(f"# REVIEW: {n}" for n in notes),
        "",
    ]
    body = yaml.safe_dump(entry, sort_keys=False, allow_unicode=True, width=100)
    return "\n".join(header) + body
