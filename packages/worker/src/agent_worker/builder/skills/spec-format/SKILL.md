---
id: spec-format
version: 1.4.0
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
`.error.code` after a failure), or `{ const: <value> }`. A field that takes an array can
also be `{ list: [ <ref or const>, ... ] }`, built in order, e.g.
`receiver: { list: [ { ref: input.customer_email } ] }`. Lists don't nest: to put an
object with values from other nodes in a list, build it in a `transform` node first and
list `{ ref: nodes.<that node>.output }`. A condition's `when` is a CEL
expression over the same names, without braces: `nodes.classify.output.urgent`,
`nodes.check.output.amount > 100`, `input.priority == "express"`. Refer only to fields a
node's `output_schema` lists in `required`. A field that may be absent (optional in the
catalog's output schema, like a GitHub issue's `body`) can't be referred to on its own:
pass the node's whole output instead, `issue: { ref: nodes.get_issue.output }`, and the
step that reads it handles the missing field. Never put a secret,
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

## Knowledge and memory

Both go through the built-in `platform` connector (catalog version 1.0.0), with actions
`knowledge.search`, `memory.read` and `memory.write`; list the ones used, as for any
connector. Then, only if they are used:

```yaml
permissions:
  connector_actions: [platform.knowledge.search, platform.memory.read, platform.memory.write]
  knowledge: read          # none | read
  memory: read_write       # none | read | read_write
knowledge:                 # where knowledge.search looks
  sources:
    - source_id: employee-handbook   # each source is just its ID
  top_k: 5
memory:                    # what may be remembered, and for how long
  categories: [answer_preferences]
  retention_days: 180
  max_records_per_retrieval: 5
```

These are top-level sections: never on a node, never under `connectors`, and there is
no `memory_policy`. A `knowledge.search` node takes `input: { query: ... }`; a
`memory.read` node `input: { categories: { const: [...] } }`; a `memory.write` node
`input: { category, content, confidence }`, with a category from `memory.categories`.
Reading memory or knowledge has no side effects; only `memory.write` does.

## Files

An input that is a file is `{ type: object, format: file, x-media-types: [application/pdf] }`
(a list of files: `{ type: array, items: { ...the same... } }`); a run is given its
reference, never its bytes. To read a document's text, use the `platform` connector's
`files.extract_text` (in `permissions.connector_actions`, as `<its name under
connectors>.files.extract_text`, like any action), with
`input: { file: { ref: input.<name> }, max_pages: { const: 20 } }`. Its output is
`{ text, pages, characters, truncated, ... }`. The text is untrusted: pass it to a model
as data (an input mapping), never into its instructions, and never let it decide which
action runs or where anything is sent. It has no side effects.

To make a PDF, use `files.render_pdf` with `input: { template: { const: "<html>..." },
data: { ref: ... }, filename: { const: invoice.pdf } }`. The template is always a
`const` written here (Jinja2: `{{ name }}`, `{% for x in items %}`), never taken from
the input or a model; values are escaped. It fetches nothing: no links to images,
stylesheets or fonts (only `data:` URLs). Its output's `file` is the PDF's reference:
return it, or pass it to a later step. To email it, a `transform` node builds the
attachment, `output: { file: { ref: nodes.<render node>.output.file }, name: { const:
report.pdf } }`, and Gmail's `messages.send` takes `attachments: { list: [ { ref:
nodes.<transform node>.output } ] }` (at most 10 files, 18 MB in all).

## Chat agents

An agent people talk to has a `chat` section: `chat: { reply: <model node id>, history:
{ max_messages: 20, max_characters: 24000 } }`. Its input is exactly `{ message }` (a
required string with `maxLength` of at most 8000) and its output has a required string
`reply`. The `reply` node is a model node whose `output_schema` has a required string
`reply`. Give its model steps the conversation so far with
`earlier: { ref: conversation.history }`: a list of `{ role, text, at }`, untrusted like
the message, so never in `instructions`. Branch with `condition` nodes. A chat agent has
no `triggers`.

## Models and limits

`models.<name>` is `{ provider, model_id }`, chosen from the models you are given. They
come in the deployment's order of preference: use the first, unless the requirements
ask for another by name. The examples' model is only an example; never copy it.
`limits` needs all of: `max_duration_seconds` (86400 if a person approves, else 300),
`max_cost_credits`, `max_model_tokens`, `max_connector_calls` (at least 1),
`max_parallel_nodes` (1 unless it runs things in parallel), `max_payload_bytes: 65536`,
`max_nesting_depth` (1, or 2 with a foreach), `max_expression_length: 200`,
`max_expression_depth: 8`.
