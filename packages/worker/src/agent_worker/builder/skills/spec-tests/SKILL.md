---
id: spec-tests
version: 1.1.0
kind: spec
description: The spec's own tests, which the test runner runs with mocks.
---

# Spec tests

Each test is `{ id, kind, input, mocks, expect }`. The test runner runs the workflow with
no models and no connectors: every model, connector, approval and wait node the run
reaches needs a mock, keyed by its node ID.

- **kind:** `functional` (a normal path), `negative` (a refusal or failure path),
  `security` (something must not happen), `connector_call` (which actions run).
- **input:** valid against `contract.input`.
- **mocks:**
  - a model or connector node: the output itself, matching the node's `output_schema`
    (for `output_schema` with `required: [ticket_id]`, the mock is
    `{ ticket_id: T-1 }`, never `{ output: { ticket_id: T-1 } }`); or
    `{ error: <code> }` to make it fail (for example `connector_error`);
  - an approval node: `{ decision: approved }` or `{ decision: rejected }`;
  - a wait node: `{ timeout: true }`, or `{ signal: <name>, payload: {...} }`.
- **expect**, any of:
  - `path`: the node IDs that run, in order, starting with `start`;
  - `not_called`: connector or emit node IDs that must not run;
  - `output`: fields of the run's output and their values;
  - `status`: `succeeded` or `failed`; `error`: the error code it failed with.

Write a test for every `end` node the requirements describe. For every approval, write
one test where it is rejected, with the action in `not_called`. For every connector
action that can fail, write one test where it fails. Each requirement's "must not" gets
a test showing it doesn't happen.
