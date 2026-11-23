"""Drafting catalog entries from an MCP server or a piece (#217): the draft leans the
safe way, says what to review, and becomes a valid entry only once reviewed."""

import pytest
import yaml

from agent_spec.catalog import CatalogEntry
from agent_spec.drafting import (
    DraftError,
    action_name,
    check,
    draft_from_mcp,
    draft_from_piece,
    render,
)

TOOLS = [
    {
        "name": "search_notes",
        "description": "Find notes.",
        "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}}},
        "outputSchema": {"type": "object", "properties": {"notes": {"type": "array"}}},
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "delete-note",
        "inputSchema": {
            "type": "object",
            "properties": {"id": {"type": "string", "maxLength": 40}},
            "additionalProperties": True,
        },
        "annotations": {"destructiveHint": True, "idempotentHint": True},
    },
    {"name": "add_note", "description": "Add one.", "annotations": {"readOnlyHint": False}},
]


def mcp():
    return draft_from_mcp(TOOLS, connector_id="notes", title="Notes", source="notes")


def test_mcp_tools_become_actions_that_lean_the_safe_way():
    entry, notes = mcp()
    actions = entry["actions"]
    assert list(actions) == ["notes.search", "note.delete", "note.add"]
    search, delete, add = actions.values()
    assert search["writes"] is False and "requires_approval" not in search
    assert search["input_schema"]["additionalProperties"] is False  # closed
    # No readOnlyHint, or a false one: a write, with approval. Idempotency never claimed.
    for write in (delete, add):
        assert write["writes"] is True and write["requires_approval"] is True
        assert "idempotent" not in write
    assert delete["input_schema"]["additionalProperties"] is True  # the server's own choice
    assert delete["description"] == "The server's delete-note tool."
    joined = "\n".join(notes)
    assert "notes.search: query: a string with no maxLength" in joined
    assert "note.delete: the tool has no description" in joined
    assert "note.delete: no readOnlyHint" in joined
    assert "note.delete: idempotentHint" in joined
    assert "note.delete: the tool declares no outputSchema" in joined
    assert "note.add: no readOnlyHint" not in joined
    check(entry)  # a valid entry, as drafted
    with pytest.raises(DraftError, match="no tools"):
        draft_from_mcp([], connector_id="x", title="X", source="x")


DESCRIBED = {
    "displayName": "Mailer",
    "description": "Send mail.",
    "auth": "OAUTH2",
    "authDetails": [
        {
            "type": "OAUTH2",
            "authUrl": "https://auth.example.com/authorize",
            "tokenUrl": "https://auth.example.com/token",
            "scope": ["mail.send", "mail.read"],
            "pkce": None,
        }
    ],
    "actions": [
        {
            "name": "send_email",
            "description": "Send one email.",
            "classification": "WRITE",
            "idempotent": True,
            "outputFields": [{"key": "id", "label": "ID", "value": "body.id"}],
            "props": {
                "to": {"type": "ARRAY", "required": True, "displayName": "To"},
                "format": {
                    "type": "STATIC_DROPDOWN",
                    "required": True,
                    "options": [
                        {"label": "Text", "value": "text"},
                        {"label": "HTML", "value": "html"},
                    ],
                },
                "attachment": {"type": "FILE", "required": False},
                "idempotency_key": {"type": "SHORT_TEXT", "required": False},
                "help": {"type": "MARKDOWN", "required": False},
            },
        },
        {"name": "list_emails", "classification": "SEARCH", "props": {}},
        {"name": "get_email", "classification": "READ", "props": {}},
        {"name": "purge_mailbox", "classification": "DESTRUCTIVE", "props": {}},
        {
            "name": "sendEmail",
            "classification": None,
            "props": {"x": {"type": "DYNAMIC", "required": True}},
        },
    ],
}


def piece(**kw):
    return draft_from_piece(
        DESCRIBED, connector_id="mailer", package="@activepieces/piece-mailer", **kw
    )


def test_a_piece_becomes_an_entry_that_cant_be_used_until_its_hosts_are_listed():
    entry, notes = piece()
    assert entry["kind"] == "piece" and entry["egress"] == []
    assert entry["auth"] == "oauth2" and entry["scopes"] == ["mail.send", "mail.read"]
    assert entry["oauth2"] == {
        "authorization_url": "https://auth.example.com/authorize",
        "token_url": "https://auth.example.com/token",
    }
    check(entry)  # valid once the hosts are filled in...
    with pytest.raises(ValueError, match="egress"):
        CatalogEntry.model_validate(entry)  # ...and refused by the catalog until then
    assert any("egress is empty on purpose" in n for n in notes)
    assert any("scopes are all the piece asks for" in n for n in notes)


def test_piece_actions_reads_writes_and_inputs():
    entry, notes = piece()
    actions = entry["actions"]
    assert list(actions) == ["email.send", "emails.list", "email.get", "mailbox.purge",
                             "sendemail"]  # fmt: skip
    send = actions["email.send"]
    assert send["writes"] and send["requires_approval"] and "idempotent" not in send
    schema = send["input_schema"]
    assert schema["required"] == ["to", "format"] and schema["additionalProperties"] is False
    assert schema["properties"]["to"]["maxItems"] == 100
    assert schema["properties"]["idempotency_key"]["maxLength"] == 1000  # text is bounded
    assert schema["properties"]["format"]["enum"] == ["text", "html"]
    assert "attachment" not in schema["properties"] and "help" not in schema["properties"]
    assert send["output_schema"]["properties"]["body"]["properties"]["id"]["description"] == "ID"
    for read in ("emails.list", "email.get"):
        assert actions[read]["writes"] is False and "requires_approval" not in actions[read]
    assert actions["mailbox.purge"]["writes"] and actions["sendemail"]["writes"]
    joined = "\n".join(notes)
    assert "email.send: attachment left out: a file" in joined
    assert "email.send: the piece says it's idempotent: if idempotency_key" in joined
    assert "mailbox.purge: the piece marks it destructive" in joined
    assert "sendemail: the piece classifies it as None: drafted as a write" in joined
    assert "sendemail: x is required by the piece" in joined
    assert "emails.list: the piece describes no output" in joined


def test_only_some_actions_and_unknown_ones_refused():
    entry, _ = piece(only=["list_emails"])
    assert list(entry["actions"]) == ["emails.list"]
    with pytest.raises(DraftError, match="no actions"):
        piece(only=["nope"])


def test_api_key_and_unsupported_auth():
    for kind, auth in (("SECRET_TEXT", "api_key"), ("BASIC_AUTH", "basic")):
        entry, _ = draft_from_piece(
            {**DESCRIBED, "authDetails": [{"type": kind, "scope": []}]},
            connector_id="m", package="p",
        )  # fmt: skip
        assert entry["auth"] == auth and "oauth2" not in entry
    entry, notes = draft_from_piece(
        {**DESCRIBED, "authDetails": [{"type": "CUSTOM_AUTH", "scope": []}]},
        connector_id="m", package="p",
    )  # fmt: skip
    assert entry["auth"] == "api_key" and any("CUSTOM_AUTH" in n for n in notes)


def test_the_rendered_draft_says_its_not_reviewed_and_is_the_entry():
    entry, notes = mcp()
    text = render(entry, notes, drafted_from="the MCP server at x")
    assert text.startswith("# DRAFT of a catalog entry")
    assert all(f"# REVIEW: {n}" in text for n in notes)
    assert yaml.safe_load(text) == entry


@pytest.mark.parametrize(
    ("binding", "name"),
    [("send_email", "email.send"), ("listUsers", "listusers"),
     ("gmail_list_drafts", "gmail_list_drafts"), ("get_email_status", "email_status.get"),
     ("Search", "search"), ("123", "a_123")],
)  # fmt: skip
def test_action_names(binding, name):
    assert action_name(binding) == name
