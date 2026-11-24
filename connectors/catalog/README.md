# Connector catalog

Every connector an agent can use is a reviewed entry here, one file per version ([ADR 0009](../../docs/adr/0009-connector-runtime-and-connections.md) §1):

```
connectors/catalog/<connector_id>/<version>.yaml
```

The validator checks each spec's `connectors` against these entries, and publishing always passes the catalog. The built-in `platform` connector (memory and knowledge, [ADR 0008](../../docs/adr/0008-memory-and-knowledge.md)) is part of every catalog and isn't defined here.

| Connector | Auth | Actions |
| --- | --- | --- |
| [`resend`](resend/1.0.0.yaml) (#100) | API key | `emails.send` (approval), `emails.get` |
| [`gmail`](gmail/1.0.0.yaml) (#103) | OAuth2 | `messages.send` (approval), `messages.search`, `messages.get` |
| [`slack`](slack/1.0.0.yaml) (#103) | OAuth2, bot token | `messages.post` (approval), `channels.history`, `channels.find` |
| [`github`](github/1.0.0.yaml) (#103) | OAuth2 | `issues.create`, `issues.comment`, `issues.get`, `issues.list` |
| [`notes`](notes/1.0.0.yaml) (#102) | API key | An example MCP connector, see [`../mcp/`](../mcp/) |
| [`google_calendar`](google_calendar/1.0.0.yaml) (#218) | OAuth2 | `events.list`, `events.get`, `free_slots.find`, `events.create` (approval) |
| [`google_sheets`](google_sheets/1.0.0.yaml) (#218) | OAuth2 | `values.get`, `rows.find`, `rows.add` (approval; values stored as entered, never as formulas) |
| [`notion`](notion/1.0.0.yaml) (#218) | OAuth2, no scopes | `pages.search`, `pages.get`, `database.query`, `pages.create` (approval), `pages.append` (approval) |
| [`linear`](linear/1.0.0.yaml) (#218) | API key | `issues.search`, `issues.get`, `issues.create` (approval), `comments.create` (approval) |

GitHub stands in for X, as the ADR allowed: X's piece needs each user's own developer-app keys (OAuth 1.0a), not a sign-in. Each entry asks for fewer scopes than the piece's own default, only what its actions need. Pieces are built and verified as described in [`../pieces/`](../pieces/). The placeholder connectors the example specs use are in [`examples/catalog/`](../../examples/catalog/).

```bash
uv run agent-spec catalog connectors/catalog                 # check and list the entries
uv run agent-spec validate --catalog connectors/catalog my-agent.yaml
```

Without `--catalog`, `agent-spec validate` uses `$AGENT_BUILDER_CATALOG` (directories separated by `:`), or `connectors/catalog` when run from the repo root.

## Drafting an entry

`scripts/catalog_draft.py` drafts an entry from what a source says about itself: an MCP server's `tools/list`, or a built piece's actions, props and auth (#217). It writes the draft to [`../drafts/`](../drafts/), with what to review listed at its top. A person reviews it and moves it here; nothing is usable before that.

## An entry

```yaml
connector_id: gmail          # the file is gmail/1.0.0.yaml
version: 1.0.0               # our catalog version, not the piece's
kind: piece                  # piece | mcp | fake (examples and tests only)
title: Gmail
auth: oauth2                 # oauth2 | api_key | basic | none
scopes: [gmail.send, gmail.read]
source: "@activepieces/piece-gmail"   # pieces and MCP: what implements it (connectors/pieces.lock)
egress: [gmail.googleapis.com]        # pieces: the only hosts the runtime lets it reach
actions:
  messages.send:
    description: Send one email from the connected account.
    writes: true               # needs side_effects: true on the node
    requires_approval: true    # specs must have an approvals rule for it
    idempotent: false          # the provider doesn't honour our idempotency key
    scopes: [gmail.send]       # the spec's connector must declare these
    rate_limit: standard       # strict | standard | relaxed
    binding: send_email        # the piece action or MCP tool
    input_schema: { ... }      # JSON Schema 2020-12
    output_schema: { ... }
errors:                        # how this provider's errors map, where the defaults don't
  - { status: 400, contains: "API key is invalid", code: not_authenticated }
  - { contains: "An API error occurred: token_revoked", code: not_authenticated }
```

The runtime maps HTTP statuses on its own (401, 403, 429, 4xx, 5xx). `errors` is for providers that don't fit: Resend answers a bad key with 400, Slack answers with 200 and `ok: false`, and some pieces rethrow the provider's error without its status. A rule without `status` matches on the message alone, and the first matching rule wins. A match is the provider's own answer, recognised in review, so a write's outcome is known, not uncertain: list only messages that mean the provider refused the request.

## What the validator checks

| Code | When |
| --- | --- |
| `unknown_connector` | The `connector_id` has no entry |
| `unknown_catalog_version` | The connector exists, but not at that version (the message lists the versions it has) |
| `unknown_catalog_action` | An action the spec declares isn't in the entry |
| `unknown_scope` / `scope_missing` | The spec asks for a scope the connector doesn't have, or leaves out one its actions need |
| `approval_rule_missing` | An action with `requires_approval` has no `approvals` rule |
| `invalid_connector_input` | A node's input misses a required field, has one a closed schema doesn't take, or has a constant the schema rejects |
| `side_effects_undeclared` | A node calls a write without `side_effects: true` |
| `side_effects_on_read` (warning) | A node marks a read as having side effects |
| `retried_write_not_idempotent` (warning) | A write without provider idempotency has a retry policy |

## At run time

A model never chooses a connector: every call comes from a connector node in the published spec. The engine also checks each call before it's dispatched (acceptance #24). The action must be declared in the spec's `connectors`, granted in its `permissions.connector_actions`, and held by the caller. The caller's grants come from the trusted run context (`RunContext.connector_actions`), never from run data. Anything else fails the node with `not_authorized`, without calling the connector.

## Reviewing an entry

An entry is a security boundary, so review it like code:
- **Writes:** every action that changes something outside the platform has `writes: true`. Sending, posting and deleting usually also need `requires_approval: true`.
- **Scopes:** each scope is the narrowest the provider offers for that action.
- **Schemas:** inputs are closed (`additionalProperties: false`) and bounded (`maxLength`, `maxItems`). They never include identity or credential fields: those come from the connection.
- **Idempotency:** set `idempotent: true` only if the provider really deduplicates on our key.
- **Unbounded reads:** a piece that pages through everything it finds (Slack's channel history, GitHub's issue list) needs a required input that bounds it, like `oldest` or `since`.
- **Inputs in paths and queries:** constrain anything the piece puts into a URL path or a search query unencoded (`owner`, `repo`, a message ID, a Gmail search term) with a `pattern`.
