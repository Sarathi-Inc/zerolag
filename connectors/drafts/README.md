# Drafts of catalog entries

`scripts/catalog_draft.py` writes drafts here (#217), from an MCP server's tools or a built Activepieces piece:

```bash
uv run python scripts/catalog_draft.py mcp --id notes --title Notes --url https://notes.internal/mcp
uv run python scripts/catalog_draft.py piece resend --only send_email,get_email_status
```

**Nothing reads this directory.** A draft is a starting point for review, not an entry. The REVIEW comments at the top of each file say what to check. The draft always leans the safe way:
- Anything not marked read-only is a write.
- Every write needs approval.
- No action claims idempotency.
- Inputs are closed and bounded.
- A piece's `egress` is left empty, so the catalog refuses the entry until someone reads the piece's source and lists the hosts it calls.

When it's reviewed, move it with `git mv connectors/drafts/<id>/<version>.yaml connectors/catalog/<id>/`. Delete the comments, and add conformance cases for a piece (see [`../pieces/README.md`](../pieces/README.md)).
