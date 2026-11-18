# Connector catalog

Every connector an agent can use is a reviewed entry here, one file per version ([ADR 0009](../../docs/adr/0009-connector-runtime-and-connections.md) §1):

```
connectors/catalog/<connector_id>/<version>.yaml
```

The validator checks each spec's `connectors` against these entries, and publishing always passes the catalog. The built-in `platform` connector (memory and knowledge, [ADR 0008](../../docs/adr/0008-memory-and-knowledge.md)) is part of every catalog and isn't defined here.

The first piece connector is [`resend`](resend/1.0.0.yaml) (#100). The first MCP connector is the example [`notes`](notes/1.0.0.yaml) (#102, see [`../mcp/`](../mcp/)). Gmail, Slack and X arrive with [#103](https://github.com/Sarathi-Inc/agent-builder/issues/103). Pieces are built and verified as described in [`../pieces/`](../pieces/). The placeholder connectors the example specs use are in [`examples/catalog/`](../../examples/catalog/).

```bash
uv run agent-spec catalog connectors/catalog                 # check and list the entries
uv run agent-spec validate --catalog connectors/catalog my-agent.yaml
```

Without `--catalog`, `agent-spec validate` uses `$AGENT_BUILDER_CATALOG` (directories separated by `:`), or `connectors/catalog` when run from the repo root.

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
```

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
