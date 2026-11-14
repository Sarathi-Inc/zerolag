# agent-spec

The agent spec models (Pydantic) and the generated JSON Schema. This is **phase 1** of the [build order](../../docs/architecture/technical-guide-v2.1.md#18-build-order).

```python
from agent_spec import load_spec

spec = load_spec("my-agent.yaml")   # raises pydantic.ValidationError if the shape is wrong
```

## What's here

| Module | Contents |
| --- | --- |
| `spec.py` | `AgentSpec` and the top-level fields from [§6](../../docs/architecture/technical-guide-v2.1.md#top-level-fields) |
| `nodes.py` | The 11 node types, `parallel` branches ([ADR 0002](../../docs/adr/0002-parallel-join-representation.md)), `condition` cases ([ADR 0003](../../docs/adr/0003-condition-expression-language.md)), and `ref`/`const` input mappings ([ADR 0004](../../docs/adr/0004-data-reference-syntax.md)) |
| `refs.py` | The data reference grammar (ADR 0004) |
| `loader.py` | `load_spec()` for YAML and JSON files, and `parse_spec()` for parsed data |
| `schema.py` | JSON Schema generation |
| `schema/agent-spec.schema.json` | The generated schema, checked in |

## What the models check, and what they don't

The models enforce **shape**:

- unknown fields are rejected;
- required fields are present, and IDs and versions are well-formed;
- node types are known;
- references are syntactically valid;
- `parallel` has at least two branches;
- `foreach` has its bounds;
- there is exactly one `start`.

They don't check **graph rules**: reachability, cycles, reference visibility, type compatibility, CEL expressions, valid join and failure-policy pairs, and whether nodes at the top level have `on_success`. Those belong to the structural and semantic validators ([#8](https://github.com/Sarathi-Inc/agent-builder/issues/8), [#9](https://github.com/Sarathi-Inc/agent-builder/issues/9), [#10](https://github.com/Sarathi-Inc/agent-builder/issues/10)).

## Design choices not covered by an ADR

These are working defaults for schema `0.1.0` and are open to change in review:

- **`model` nodes keep instructions and data apart.** `instructions` is a fixed string, and data arrives through the `input` mapping, never by being pasted into the prompt. This avoids a templating language for now, and keeps untrusted data out of the instruction text (§17, prompt injection).
- **`transform` nodes only map.** They combine references and constants into a new object. Computed transforms wait for their own ADR (see ADR 0003, Consequences).
- **Every limit is required.** There are no platform defaults hidden in the spec. The operational validator can then check consistency without guessing.
- **Costs are in credits** (`max_cost_credits`), matching the rate card in §14, not in provider currency.
- **`on_success` is optional on most nodes,** because a node without one ends its branch or `foreach` body (ADR 0002). The semantic validator requires it at the top level.
- **`spec.tests[].expect` is free-form** until the test harness defines its format (phase 8).

## Updating the schema

Edit the models, then regenerate the schema:

```bash
uv run python -m agent_spec.schema --write
```

A test fails if the checked-in schema doesn't match the models.
