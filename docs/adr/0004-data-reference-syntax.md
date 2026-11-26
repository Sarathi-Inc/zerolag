# 0004. Data reference syntax

- Status: accepted
- Date: 2026-11-14 (proposed), 2026-11-14 (accepted)
- Issue: [#5](https://github.com/Sarathi-Inc/agent-builder/issues/5)
- Amended: lists of references and constants ([#247](https://github.com/Sarathi-Inc/agent-builder/issues/247): proposed and accepted 2026-11-26)

## Context

Nodes pass data to each other. The [technical guide, §6](../architecture/technical-guide-v2.1.md#dataflow-and-control-rules) sets these rules:

- Data references are **resolvable statically** and **type-checked at publish time**.
- Outputs are **node-scoped**: a node can't overwrite another node's output.
- Every branch gets the same **immutable upstream snapshot**, and only the selected branch runs.
- Each `foreach` item has **its own scope** and a stable key.

Two accepted ADRs depend on this one:

- [ADR 0002](0002-parallel-join-representation.md) uses `nodes.<id>.output` for branch outputs, and forbids references between sibling branches.
- [ADR 0003](0003-condition-expression-language.md) requires references to be valid CEL field selections, so conditions can use them directly.

This ADR defines what a reference looks like, what it can point at, where each target is visible, and how its type is worked out.

## Decision

### Grammar

A reference is a **root** followed by a **path**:

```
reference = root path*
path      = "." identifier | "[" integer "]" | "[" string "]"
identifier = [a-z][a-z0-9_]*
```

- Index and key segments must be **constants**. There are no wildcards and no computed indexes.
- `["key"]` is for object keys that aren't valid identifiers, for example `input.headers["x-request-id"]`.
- Every valid reference is also a valid CEL field selection, so the same string works in mappings and in `condition` expressions.

### Roots

| Root | Points at | Visible |
| --- | --- | --- |
| `input.<path>` | The caller's input, validated against `contract.input` | Everywhere |
| `nodes.<id>.output.<path>` | The output of a node that has completed | See *Visibility* below |
| `nodes.<id>.error` | The canonical error of a node that failed | Only on the path reached through that node's `on_failure` edge |
| `each.<foreach_id>.item` / `each.<foreach_id>.index` | The current item and its index | Only inside that `foreach` body, including nested scopes |
| `run.execution_id`, `run.agent_id`, `run.agent_version` | Read-only facts about the current run | Everywhere |

`nodes.<id>.error` has a fixed shape: `{ code, message, retryable, attempts }`. `code` is a canonical error (§13), and `message` is safe to show: it never contains secrets, provider credentials or another tenant's data.

**Deliberately not referenceable:** tenant, principal, caller and connection IDs, credentials, budgets, and anything else from the trusted execution envelope. The platform binds these outside the spec (§5, §11). Exposing them as data would invite exactly the identity-from-data mistakes the guide forbids. `memory` and `knowledge` are reached through nodes whose outputs are then referenced, never through a root of their own.

### Visibility

A node `N` may reference `nodes.X.output` under these rules:

1. **Guaranteed:** `X` is on every path from `start` to `N`. In graph terms, `X` dominates `N`. The reference has `X`'s declared output type.
2. **Possible:** `X` is upstream of `N`, but not on every path, for example because it sits on one side of a `condition`. The reference is allowed but **optional**. In expressions it needs a `has(nodes.X)` guard, using the same rule as ADR 0003. In input mappings it may only fill an optional input field.
3. **Hidden by structure:**
   - Nodes inside a `parallel` branch or a `foreach` body are invisible outside it. Downstream nodes use the `parallel` or `foreach` node's own output instead (ADR 0002).
   - Sibling branches can't see each other.
4. **Never:** a reference to a node that is not upstream of `N`, or to `N` itself, is an error.

`nodes.X.output` is never visible on the path reached through `X`'s `on_failure` edge; only `nodes.X.error` is visible there.

### Types

The type of a reference comes from the JSON Schema of its root, followed segment by segment:

- `.field`: the field's schema. The result is optional unless the field is in `required`.
- `[n]`: the array's item schema. The result is optional unless the schema guarantees `minItems > n`.
- `["key"]`: the property schema, or the `additionalProperties` schema. The result is optional unless the key is required.
- A path that the schema doesn't allow is an error. That includes properties not declared on an object with `additionalProperties: false`.

The checker gives every reference a type plus an *optional* flag. ADR 0003 and node input mappings then use that result.

### Using references in node inputs

A node's input mapping says, field by field, where each value comes from. Each field is either a reference or a literal, **written explicitly**:

```yaml
- id: send_receipt
  type: connector
  connector: gmail
  action: messages.send
  input:
    to:        { ref: nodes.lookup_customer.output.email }
    subject:   { const: "Your receipt" }
    amount:    { ref: input.amount }
    reference: { ref: run.execution_id }
```

- A plain string is never treated as a reference. That removes any ambiguity between `"input.amount"` the literal and `input.amount` the reference.
- Each mapped field must type-check against the node's input schema. Optional references may only fill optional fields.
- V1 has no string interpolation in mappings. Combining values is the job of a `transform` node.
- Prompt templates for `model` nodes will use the same reference grammar. Their templating syntax is decided with the `model` node design, not here.

### Lists (amendment, accepted 2026-11-26, #247)

Many actions take an array: an email's recipients and attachments, or a sheet's rows. A field that could only be one reference or one constant couldn't build an array from values in the run, such as a PDF a step just rendered, or the customer's address. So a field that takes an array may also be a **list of references and constants**:

```yaml
- id: attachment
  type: transform
  output:
    file: { ref: nodes.render.output.file }
    name: { const: report.pdf }
  output_schema: { ... }
- id: send
  type: connector
  connector: gmail
  action: messages.send
  input:
    receiver:    { list: [ { ref: input.customer_email } ] }
    attachments: { list: [ { ref: nodes.attachment.output } ] }
```

- **Each item is a reference or a constant**, and is checked against the field's item schema. Lists don't nest, and items are never objects with references inside. Building an object is a `transform` node's job, as before.
- **The list is built in order.** An item that's an absent optional reference is left out. The validator counts only the items that are always there against the field's `minItems`, or against one item if the field is required.
- **At most 50 items.** A list may not exceed the field's `maxItems`.
- **Not a new schema version.** No spec that was valid before changes meaning. A worker older than this change refuses a spec that uses a list, rather than misreading it, but workers and the validator ship together.

### Run-time behaviour

- References resolve against the node's immutable input snapshot, which the engine records in the checkpoint. A replayed run therefore sees exactly the same values.
- A node's output is written once, when the node completes, and never changes afterwards.
- Large outputs may be stored outside workflow history (§9). References to them still resolve to the declared type; how the value is stored is invisible to the spec.

### Node IDs

- Node IDs match `[a-z][a-z0-9_]{0,62}` and are unique across the whole workflow, including nested branches and `foreach` bodies.
- IDs can't be CEL reserved words, such as `in`, `as`, `if`, `else`, `for`, `let`, `loop`, `var`, `true`, `false` or `null`. The validator holds the full list.

## Resolved review questions

1. **Possible references are allowed.** A node may reference an upstream node that might not have run, but only as an optional value: guarded by `has()` in expressions, or filling an optional input field.
2. **`run.*` stays minimal.** Only `execution_id`, `agent_id` and `agent_version`. No start time, so time stays out of conditions, consistent with ADR 0003.
3. **Explicit mappings only.** Input mappings always use `{ ref: ... }` or `{ const: ... }`. There is no bare-string shorthand.

## Consequences

- One grammar works across input mappings and conditions, and the type checker is shared between them.
- The validator needs a dominance analysis over the workflow graph, plus scope tracking for `parallel` branches and `foreach` bodies.
- Specs are a little more verbose because of the explicit `ref`/`const`. In return, mappings are unambiguous, which matters for specs generated by the chat builder.
- Identity and credential data can't flow through workflow data. A connector or model node that needs identity gets it from the platform, never from a reference.
- The reference grammar has no wildcards or computed indexes. Iteration and lookups go through `foreach` and `transform` nodes.
