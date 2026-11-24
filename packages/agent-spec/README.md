# agent-spec

The agent spec models (Pydantic) and the generated JSON Schema. This is **phase 1** of the [build order](../../docs/architecture/technical-guide-v2.1.md#18-build-order).

## Validate a spec

```bash
uv run agent-spec validate my-agent.yaml            # human-readable report, exit 1 on errors
uv run agent-spec validate a.yaml b.yaml --strict   # warnings fail too
uv run agent-spec validate my-agent.yaml --format json
uv run agent-spec validate my-agent.yaml --catalog connectors/catalog   # check connectors (ADR 0009)
uv run agent-spec catalog connectors/catalog        # check and list catalog entries
uv run agent-spec schema                            # print the JSON Schema
```

Example output:

```
✗ my-agent.yaml: 2 errors
  error   semantic    workflow.route: workflows must be acyclic; ... route -> send -> route [cycle]
  error   security    workflow.send.action: 'gmail.messages.send' is not in permissions.connector_actions [action_not_permitted]
```

From Python:

```python
from agent_spec.catalog import load_catalog
from agent_spec.validation import validate_file

report = validate_file("my-agent.yaml", load_catalog("connectors/catalog"))
if not report.ok:
    for issue in report.errors:
        print(issue)
```

An invalid spec can't be packaged or published: publishing requires `report.ok`.

## What's here

| Module | Contents |
| --- | --- |
| `spec.py` | `AgentSpec` and the top-level fields from [§6](../../docs/architecture/technical-guide-v2.1.md#top-level-fields) |
| `nodes.py` | The 11 node types, `parallel` branches ([ADR 0002](../../docs/adr/0002-parallel-join-representation.md)), `condition` cases ([ADR 0003](../../docs/adr/0003-condition-expression-language.md)), and `ref`/`const` input mappings ([ADR 0004](../../docs/adr/0004-data-reference-syntax.md)) |
| `refs.py` | The data reference grammar (ADR 0004) |
| `loader.py` | `load_spec()` for YAML and JSON files, and `parse_spec()` for parsed data |
| `schema.py` | JSON Schema generation |
| `validation/` | The four validation stages, the CEL checker and the reference resolver |
| `cli.py` | The `agent-spec` command |
| `schema/agent-spec.schema.json` | The generated schema, checked in |

## What each stage checks

| Stage | Checks |
| --- | --- |
| **shape** (the models) | Unknown fields, required fields, ID and version formats, node types, reference syntax, `parallel` has two or more branches, `foreach` bounds, one `start` |
| **structural** | Contract and output schemas are valid JSON Schema; edges, models, connectors, actions and retry policies resolve; IDs are unique; edges stay inside their scope; test inputs match `contract.input` |
| **semantic** | Every node is reachable; no cycles; an `end` is reachable; top-level nodes have `on_success`; `fail_fast` only with `all_success`; references are visible and type-check (ADR 0004); CEL conditions parse and type-check (ADR 0003); end and transform outputs match their schemas; branch and body outputs are always present |
| **security** | No embedded secrets; connector actions are permitted; actions that need approval sit on an approval's *approved* path; node permissions are granted; side effects are allowed; identity fields are never passed as data; memory and knowledge access is configured; unused permissions are warned about |
| **operational** | Concurrency, nesting depth, budgets, timeouts, waits, tokens, payload size and expression size all fit within `limits` |

## Memory and knowledge: the `platform` connector

Agents use memory and knowledge through connector nodes on the built-in `platform` connector (ADR 0008, [`catalog.py`](src/agent_spec/catalog.py)). See [`examples/policy-answers.yaml`](../../examples/policy-answers.yaml).

| Action | Input | Needs |
| --- | --- | --- |
| `knowledge.search` | `query`, optional `top_k` | `knowledge` with `sources`, and `permissions.knowledge: read` |
| `memory.read` | optional `categories`, `limit`, and `query` (ranks by meaning, #220; `by_meaning: false` when it couldn't) | `memory`, and `permissions.memory: read` or `read_write` |
| `memory.write` | `category`, `content`, optional `confidence`, `needs_confirmation` | `memory`, `permissions.memory: read_write`, and a category in `memory.categories` |

The security stage checks the catalog version and actions, each node's input against the action's schema (constant values included), and the rules above. `knowledge.sources` names sources by their stable key (such as `employee-handbook`) or ID. At run time, the platform takes the tenant and caller from the run's trusted context, and the agent's policy from the spec. A node can only narrow them: fewer categories, fewer results, never more.

## Design choices not covered by an ADR

These are working defaults for schema `0.1.0` and are open to change in review:

- **`model` nodes keep instructions and data apart.** `instructions` is a fixed string, and data arrives through the `input` mapping, never by being pasted into the prompt. This avoids a templating language for now, and keeps untrusted data out of the instruction text (§17, prompt injection).
- **`transform` nodes only map.** They combine references and constants into a new object. Computed transforms wait for their own ADR (see ADR 0003, Consequences).
- **Every limit is required.** There are no platform defaults hidden in the spec. The operational validator can then check consistency without guessing.
- **Costs are in credits** (`max_cost_credits`), matching the rate card in §14, not in provider currency.
- **`on_success` is optional on most nodes,** because a node without one ends its branch or `foreach` body (ADR 0002). The semantic validator requires it at the top level.
- **`spec.tests[].expect` is free-form** until the test harness defines its format (phase 8).
- **`limits.max_duration_seconds` includes durable waits and approvals.** The run deadline is absolute (§9), so a 7-day `wait` needs a duration limit of at least 7 days.
- **Output shapes of container nodes:**
  - `foreach` outputs an array of its body's outputs;
  - `approval` outputs `{ decision, approver }`;
  - `parallel` follows ADR 0002. For `any_success` the winner's output is untyped, because it can come from any branch.
- **CEL guards only count when joined with `&&`.** For example, `has(x.a) && x.a > 1` is accepted, but `!has(x.a) || x.a > 1` is not.
- **List indexes need `minItems`.** `x[0]` is only guaranteed if the schema declares `minItems > 0`. Otherwise it counts as possibly absent, and `has()` can't guard an index.
- **Secret detection uses specific patterns** (cloud keys, tokens, private keys, credential assignments). Generic-looking strings aren't flagged, because a false positive would block publishing.

## Schema versions

The current schema is **0.2.0** (`schema_version: "0.2.0"`). Runs in flight carry the spec they started with, so older documents are **upgraded on load** by `agent_spec.migrations` before validation, and `agent-spec validate` warns that the file should be updated.

| Version | Change | Upgrade |
| --- | --- | --- |
| 0.2.0 | Node-level `max_attempts` removed; attempts come only from `retry_policy` (#48) | Dropped. It never had an effect; a value other than 1 produces a note. |
| 0.1.0 | First schema | — |

A migration may only drop or rename things that never affected how a run behaves. Anything else needs a new major version and an ADR. The worker's replay tests use histories recorded with older versions, so a migration that breaks in-flight runs fails CI.

## Updating the schema

Edit the models, then regenerate the schema:

```bash
uv run python -m agent_spec.schema --write
```

A test fails if the checked-in schema doesn't match the models.
