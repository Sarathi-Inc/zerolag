---
id: approval-workflow
version: 1.1.0
kind: pattern
description: A person approves the exact action before anything with a side effect happens.
---

# Approval before side effects

Use this whenever the agent sends, writes, files, pays, posts or deletes anything outside
itself, and always when the requirements say a person must approve.

1. Prepare everything the action will use first (a model drafts it, a connector reads
   what it needs). Nothing with a side effect happens yet.
2. An `approval` node shows the approver **the exact payload** the action will use:
   the same fields, from the same nodes. `approver_roles` are the roles the requirements
   name (for example `support_lead`, `billing_manager`). `expires_after_seconds`: 86400
   unless the requirements say otherwise.
3. `on_success` goes to the action; `on_rejected` goes to an `end` node that says it was
   rejected (for example `status: { const: rejected }`) and does nothing else.
4. The action uses the same data the approver saw, and nothing the approver didn't see.
5. If the action can fail, its `on_failure` goes to an `end` that reports the failure.

Never put an action with a side effect before its approval, on any path. Never let a
condition skip the approval on the way to the action.

The `approvals` list names connector actions only (`connector_id.action`, one the spec
grants). An `emit` (an event sent out, such as a webhook) has no connector action: its
approval step is the whole approval, with no `approvals` entry.
