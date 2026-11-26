# Example agent specs

Hand-written specs that show how to use the [agent spec](../packages/agent-spec/). Every file here is checked in CI: the valid examples must pass `agent-spec validate --strict`, and each invalid example must fail with the errors it declares.

```bash
uv run agent-spec validate --strict --catalog connectors/catalog --catalog examples/catalog examples/*.yaml
uv run agent-spec validate --catalog examples/catalog examples/invalid/cycle.yaml
```

## Valid examples

| File | What it shows |
| --- | --- |
| [`reply-approval.yaml`](reply-approval.yaml) | A `model` draft, a human `approval` bound to that exact draft, and an `emit`. It needs no outside accounts, so it's the [walkthrough](../docs/walkthrough.md)'s agent |
| [`support-triage.yaml`](support-triage.yaml) | A schema-constrained `model` step, a CEL `condition`, a connector write with a failure path, and reading `nodes.<id>.error` on that path |
| [`invoice-reminders.yaml`](invoice-reminders.yaml) | A bounded `foreach` with a per-item key and budget, and human `approval` bound to the exact payload. An `approvals` rule makes the send impossible without it. |
| [`account-brief.yaml`](account-brief.yaml) | `parallel` branches with `all_success` and `fail_fast` (ADR 0002), reading branch outputs through the parallel node, and a mapping-only `transform` |
| [`notes-search.yaml`](notes-search.yaml) | A custom connector, the example Notes MCP server (`notes`), behind the same interface as pieces. Packaged with the Notes server image, it runs over stdio in the run's sandbox: `packages/worker/tests/test_sandboxed_run.py`. |
| [`issue-escalation.yaml`](issue-escalation.yaml) | Real catalog connectors (`github`, `slack`): a read whose output is untrusted data, a model draft, and a post that needs approval. Run end to end, with the real pieces, in `packages/worker/tests/test_first_connectors.py`. |
| [`support-chat.yaml`](support-chat.yaml) | A chat agent (ADR 0020): a `chat` section, its fixed contract (`message` in, `reply` out), the conversation's history (`conversation.history`) given to its model steps as data, and a `condition` after the reply |
| [`helpdesk-chat.yaml`](helpdesk-chat.yaml) | A chat agent that remembers: the conversation's history within a conversation, and `memory.read` and `memory.write` (one category) across them. It runs on Claude Haiku 5.5. The [walkthrough](../docs/walkthrough.md)'s chat agent |
| [`weekly-report.yaml`](weekly-report.yaml) | A `schedule` trigger (every Monday, 09:00 London time) whose firing time is the run's input, and a PDF rendered from a template reviewed with the spec (`files.render_pdf`) |
| [`document-digest.yaml`](document-digest.yaml) | A file input (`format: file`), its text read with `files.extract_text` (untrusted data), a mapping-only `transform`, and a PDF digest made with `files.render_pdf`. The [walkthrough](../docs/walkthrough.md)'s files agent |
| [`emailed-report.yaml`](emailed-report.yaml) | A rendered PDF emailed from Gmail as an attachment, after a person approves: a `transform` builds the attachment, and `{ list: [...] }` fills the send's `attachments` and `receiver` |
| [`inbox-pdf-reply.yaml`](inbox-pdf-reply.yaml) | All of phase 14 in one: a Gmail trigger on new email, the email's PDF attachment as a scanned run file, `files.extract_text`, a reply PDF from `files.render_pdf`, and, after an approval, a reply to the sender with it attached. The [walkthrough](../docs/walkthrough.md) §11's last agent |
| [`order-status-follow-up.yaml`](order-status-follow-up.yaml) | Durable `wait` nodes with deadlines and timeout paths, `emit`, and an optional input guarded with `has()` |

The model names are placeholders, except `helpdesk-chat.yaml`'s (Claude Haiku 5.5). Except in `issue-escalation.yaml` and `notes-search.yaml`, which use the real `github`, `slack` and `notes` entries, the connectors (`billing`, `crm`, `helpdesk`, `example_mail`) are placeholders too: their catalog entries are in [`catalog/`](catalog/), with `kind: fake`, so the examples are checked against action schemas, scopes and approval rules like real specs.

## Invalid examples

Each file in [`invalid/`](invalid/) starts with a comment that says what's wrong, followed by `# expect: <codes>`, the issue codes the validator must report.

| File | Rejected because |
| --- | --- |
| `cycle.yaml` | Two steps loop. Loops must use a bounded `foreach`. |
| `unreachable-node.yaml` | No edge leads to a step |
| `missing-limits.yaml` | Every limit is required |
| `embedded-secret.yaml` | An API key is pasted into a constant |
| `undeclared-action.yaml` | A connector action is neither declared nor permitted |
| `approval-bypassed.yaml` | An action that needs approval runs without one |
| `unguarded-optional.yaml` | A condition reads an optional field without `has()`, and mixes int with double |
| `identity-as-data.yaml` | `tenant_id` is passed as workflow data |
| `reference-into-branch.yaml` | A step inside a `parallel` branch is read from outside it |
