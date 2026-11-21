---
id: spec-format
version: 1.1.0
kind: spec
description: How to write an agent spec (schema 0.2.0) that the strict validator accepts.
---

# Writing an agent spec

Write YAML with these top-level sections, in this order:
`schema_version: "0.2.0"`, `id` (lowercase, dashes), `version: 1.0.0`, `metadata`
(`name`, `owner`, `description`), `contract` (`input` and `output`, JSON Schemas of type
object with `required`, `properties` and `additionalProperties: false`), `models`,
`connectors`, `permissions`, `limits`, `approvals`, `workflow`. Leave out `tests`: the
test writer adds them.

## Nodes

`workflow.nodes` is a list. Every node has an `id` (lowercase, underscores) and a `type`.
Each node names the next one in `on_success` (except `end` and `condition`). Every node
must be reachable from `start`, and every path must reach an `end`.

| type | required fields | notes |
| --- | --- | --- |
| start | on_success | exactly one, first |
| model | model, instructions, output_schema, max_output_tokens | `model` names an entry in `models`; `input` maps names to data |
| connector | connector, action, output_schema | `connector` names an entry in `connectors`; set `side_effects: true` if the action writes; `on_failure` names a node to go to if it fails |
| condition | cases (each `when`, `next`), default | **`default` is required**: the node to go to when no case matches |
| approval | payload, approver_roles, expires_after_seconds, on_rejected | pauses until a person approves the exact payload |
| wait | signal, deadline_seconds, on_timeout | pauses until a named signal or the deadline |
| transform | output, output_schema | builds data from other data, no model |
| emit | destination, payload | sends an event out (`destination: webhook`); `side_effects: true` |
| foreach | items, item_key, max_items, max_concurrency, budget, body | `body` is a list of nodes |
| end | output (optional) | maps the run's output fields; every required `contract.output` field must be set |

## Data

A value is `{ ref: input.<field> }`, `{ ref: nodes.<node_id>.output.<field> }` (or
`.error.code` after a failure), or `{ const: <value> }`. A condition's `when` is a CEL
expression over the same names, without braces: `nodes.classify.output.urgent`,
`nodes.check.output.amount > 100`, `input.priority == "express"`. Never put a secret,
token, password or API key in a spec, and never map who the caller is (identity comes
from the platform, not the data).

## Connectors and permissions

`connectors` is a map by name, never a list. For each connector, `connectors.<name>` has
`connector_id` and `version` exactly as in the catalog, `actions` (a list of action
names, as strings) and `scopes` (only the scopes those actions need), for example:

```yaml
connectors:
  helpdesk: { connector_id: helpdesk, version: 1.0.0, actions: [tickets.create], scopes: [tickets.write] }
```

`permissions.connector_actions` lists every action used, as `<connector_id>.<action>`,
and nothing else. Set `permissions.side_effects: true` if any
node has side effects. Every catalog action with `requires_approval: true` needs an
approval node before it on every path and an entry in `approvals`:
`{ connector_action: <connector_id>.<action>, approver_roles: [...], expires_after_seconds: N }`.

## Models and limits

`models.<name>` is `{ provider, model_id }`, chosen from the models you are given.
`limits` needs all of: `max_duration_seconds` (86400 if a person approves, else 300),
`max_cost_credits`, `max_model_tokens`, `max_connector_calls` (at least 1),
`max_parallel_nodes` (1 unless it runs things in parallel), `max_payload_bytes: 65536`,
`max_nesting_depth` (1, or 2 with a foreach), `max_expression_length: 200`,
`max_expression_depth: 8`.
