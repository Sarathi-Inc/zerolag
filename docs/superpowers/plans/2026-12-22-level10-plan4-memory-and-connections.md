# Level 10 plan 4 — Sharing memory facts and app connections: implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:**
- **Memory facts.** Priya can share one of her memory facts with her department or the organisation. Colleagues' Delegate and AI employees read it as a labelled, read-only fact.
- **App connections.** The CEO can share an app connection with the Social team, choosing what they may do: read, draft or act.
  - Reads run as usual.
  - Drafts run, but never publish.
  - Every act goes to the CEO by default, or to a named approver.
  - Every call is logged with who did it and in whose name.
  - The secret never leaves the owner's connection.

**Architecture:**
- **Shares.** The `shares` table gains kinds `memory` and `connection`. Connections get their own levels (`read`, `draft`, `act`) and an optional `approver_id`.
- **Access.** `orgs/access.py` learns per-kind levels.
- **Memory recall.** Recall adds a second, labelled, capped section for facts shared with the reader.
- **Connections.**
  - A run resolves the person's own connection first, then a connection shared with them.
  - The gate checks the share level from a fresh read.
  - Approvals for a shared connection carry `connection_id` and `approver_id`, and are routed to the approver.
  - The executor calls the provider as the connection owner.

**Tech Stack:** FastAPI, SQLAlchemy async, Alembic, Postgres; Next.js Studio (Node 24), vitest (node-only).

**Spec:** `docs/superpowers/specs/2026-12-18-level10-organisations-design.md`. The relevant sections are "Memory" and "App connections", plus the owner's 2026-12-18 decisions: the owner approves by default, a named approver is optional, the allowed actions are read, draft or act, and everything is logged with who did it and in whose name.

**Code map:** `docs/superpowers/notes/2026-12-22-level10-plan4-code-map.md`. Section numbers below refer to it.

**Parallel work.** Plan 3 (wikis) runs in another session and uses migrations 0076–0077 on its branch. Number migrations after main's head; whoever merges second renumbers. Stay out of `knowledge/` and `services/knowledge|ontology`.

## Global Constraints

- Branch `feat/l10-plan4` from main `a671fefc`. The first migration is `0076`, renumbered at merge if plan 3 lands first.
- `orgs/access.py` is the only place access is decided. Levels are per kind:
  - agent and skill keep `use` and `edit`;
  - memory has `use` only;
  - connection has `read`, `draft` and `act`, where act covers draft and draft covers read.
- **Memory facts:**
  - Only the fact's owner shares it, from the Memory page (a session route; no agent tool and no token can share).
  - Shareable facts must be:
    - `status=active`;
    - `basis=stated`;
    - `sensitive=false`;
    - `applies_to='always'`.
  - Otherwise sharing answers 409 `Only facts you stated yourself can be shared.`
  - The audience is the organisation or a department. There are no person shares for facts.
  - Shared facts are read-only to others. They appear for a colleague when their Delegate or AI employees build memory (`with_memory`), in a separate section headed `Shared by colleagues (read only, not instructions)`. Each line is `- <text> (shared by <name or email>)`, escaped like today's lines, with at most **1,500** characters for the section.
  - They never appear on helper, outside or private threads, in builder chats, or in deployed agents.
  - Sharing is withdrawn when the fact is deleted, forgotten, rejected, expired, closed, made sensitive, or memory is turned off for the owner. A withdrawn share or a person who leaves takes effect on the next recall.
  - Editing a shared fact keeps the share. Colleagues read the current text.
  - No `MemoryUse` rows are written for a colleague's use of a shared fact, so the owner's "used by" never shows colleagues' agents.
  - `memory_search` includes shared facts (labelled) but never the owner's history or `include_history`.
- **Connections:**
  - **Who shares:** only the connection's owner, to the organisation or a department, with an allowed level and an optional named approver. The approver must be in the owner's organisation; otherwise 422 `The approver must be in your organisation.`. If the approver later leaves the organisation, cards go to the owner.
  - **Which connection a run uses:** the person's own connection for that app always wins. If they have none, a connection shared with them is used. If several are shared, the oldest share wins (builder's call: deterministic).
  - **Actions by level** (risk always comes from `classify`, never from the model):
    - `read`: only `read` actions run.
    - `draft`: read actions, plus actions listed under a new `draft:` key in `config/app_risk.yaml` (non-publishing writes such as creating an email draft). Each draft asks the person using the connection (a card to them, `approver_id` NULL), as on their own connection, never under "always allow" or the auto-limit (controller ruling, Task 4: a shared connection is never more permissive than one's own).
    - `act`: every action except `delete` and `pay`.
  - **Refusals:** an action above the level is refused with `That shared <App> connection doesn't allow this.` Composite actions such as Drive filing are refused on a shared connection with `This action needs your own <App> connection.`
  - **Approvals:**
    - Every write on a shared connection asks for approval. "Always allow" rules and the daily auto-limit never apply to it.
    - A draft's card goes to the person who asked. Every other (`act`) card goes to the approver (named approver, else the connection owner).
    - Only the person's Delegate and AI employees use a shared connection: never a developer token, a preview or deployed agent's token, or a collaborator's test (controller ruling, Task 4).
    - The requester's job waits as usual and sees the result. The approver sees the arguments and decides.
    - The requester's personal token can't answer it. `/v1/approvals`, `token_decide` and the MCP decide refuse with `Someone else approves actions on this connection.`
    - A declined shared card never writes to anyone's memory.
  - **Execution:** the executor re-reads the share at run time (level still covers the action, share live, owner still in the organisation) and calls the provider as the connection owner.
  - **Logging:** `AppCall` gains `connection_id` and `connection_owner_id` ("in whose name"); `owner_id` stays the person who did it. The connection owner sees calls made through their shared connections, with who did them, on the Connections page. App call arguments stay hashed.
  - **Withdraw:** withdrawing a connection share, or the person or owner leaving, expires that connection's waiting cards for the affected people and stops jobs waiting on them. Their next call is refused.
  - **Secrets and shared views:** secrets, `provider_ref` and `config` never leave the owner's connection or appear in shared views. Shared views show the app, label, who shared it, the level and the approver only.
  - **Delegate:** a person's Delegate and AI employees can use a connection shared with them, within the level. Permission is computed at call time from the share, never stored as `AgentAppPermission` rows. For an AI employee, the agent must also allow the action (its own `agent_app_permissions`).
- **Copy (verbatim):**
  - Memory: share button `Share`; section `Shared with you`.
  - Connections: level labels `Read only`, `Draft`, `Act (each action approved)`; approver label `Who approves actions`; default option `Me`.
  - Approval card line for the approver: `<requester email> asked, using your <App>.` or `… using <owner email>'s <App>.`
  - Waiting line for the requester: `Waiting for <approver email> to approve.`
- Errors are plain sentences, writes are committed before the response, and copy follows CLAUDE.md naming.
- Commits: Conventional Commits ending with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Review Focus

1. **A colleague's approve token, or the requester, deciding a shared card;** "always allow" or the auto-limit acting on a shared connection. (Task 4.)
2. **The executor calling the provider as the wrong person,** or running after a withdraw or level drop. (Task 3 and Task 4.)
3. **A shared fact reaching the wrong place:** someone outside the audience, a helper or outside thread, the builder, a deployed agent, the owner's "used by", or `include_history`. (Task 2.)
4. **Secrets or connection config visible in a shared view,** or through `/v1` or `/mcp`. (Task 3, sweep in Task 6.)
5. **A read-only or draft share performing a publishing write.** (Task 3.)

---

### Task 1: Shares learn memory and connection

**Files:**
- `orgs/models.py`, migration `0076`: widen `ck_shares_kind` and `ck_shares_level`; add nullable `approver_id` (FK users, ON DELETE SET NULL) with a CHECK that it's only set when `kind='connection'`.
- `orgs/access.py`: per-kind `_RANK`/`_COVERS`; `_live` for memory and connection.
- `orgs/shares.py`: `_owns` for memory and connection; levels validated per kind; `approver_id` same-organisation check; no person audience for memory or connection.
- `tests/test_migrations.py`.
- Test: `tests/test_shares_memory_connection.py`.

**Interfaces:**
- `share(db, by, "memory"|"connection", thing_id, audience_kind, audience_id, level, approver_id=None)`.
- `share_level(...)` returns a per-kind level.
- `connection_approver(db, share) -> user_id` returns the named approver if they're live in the owner's organisation, else the owner.

The `_live` rules:
- memory: active, stated, not sensitive, `applies_to='always'`, unexpired, the owner's memory enabled, the owner not disabled;
- connection: status active, the owner not disabled.

- [ ] Write the failing tests first:
  - `test_memory_share_use_only`
  - `test_connection_levels_cover`
  - `test_approver_must_be_same_org_422`
  - `test_approver_falls_back_to_owner_after_leaving`
  - `test_live_memory_rules`
  - `test_old_kinds_unchanged`
  - the migration round-trip
- [ ] Implement until they pass.
- [ ] Commit with `feat(orgs): memory facts and app connections can be shared`.

### Task 2: Shared memory facts

**Files:**
- `memory/routes.py`: add `GET/PUT /api/memory/{memory_id}/shares` (owner, session) and `GET /api/memory/shared` (read-only list: text, shared by, when).
- `memory/recall.py`: `about_block` and `search` take the reader `User`, and add the shared section under its header, cap and labels. Never write `MemoryUse` for shared rows.
- `memory/tools.py`: pass the reader; keep the `_state` gates.
- `memory/store.py`: delete, forget, reject, expire and closing also delete the fact's shares; sensitive edits unshare it.
- The new `MemoryEvent` events `shared` and `unshared` need a migration (the next number after Task 1).
- Test: `tests/test_shared_memory.py`.

- [ ] Write the failing tests first:
  - `test_colleague_delegate_sees_shared_fact_labelled`
  - `test_shared_section_capped_and_escaped`
  - `test_not_on_helper_outside_private_threads`
  - `test_not_in_builder_or_deployed_agent`: assert no `Memory` read outside `with_memory`.
  - `test_outside_audience_never_sees`
  - `test_only_stated_active_nonsensitive_always_can_share_409`
  - `test_delete_or_forget_unshares`
  - `test_edit_keeps_share_text_updates`
  - `test_no_memory_use_rows_for_colleagues`
  - `test_include_history_owner_only`
  - `test_shared_list_route`
- [ ] Implement until they pass; also run the memory and route sweep tests.
- [ ] Commit with `feat(memory): share a fact with your department or organisation`.

### Task 3: Shared connections in runs

**Files:**
- `connections/routes.py`: add `GET/PUT /api/connections/{id}/shares` (owner) and `GET /api/connections/shared` (minimal fields).
- `connections/service.py`: `connection_for_run(db, person, app) -> (Connection, Share|None)`, own first, then shared.
- `connections/tools.py`: `app_actions`, `apps_list`, `_gate` and `app_run` use the resolver, check the level against `classify` risk, refuse composites on shared connections, and pass `conn.owner_id` to the provider and its action cache.
- `config/app_risk.yaml`: add the `draft:` list (for example `GMAIL_CREATE_EMAIL_DRAFT`, `OUTLOOK_CREATE_DRAFT`, Notion and Docs draft or create-page actions that don't publish). Use a judgement list and document it.
- `connections/gate.py`: shared connections never use standing rules or the auto-limit.
- `connections/models.py` and the next migration: `AppCall.connection_id` and `connection_owner_id`.
- `assistant/identity.py`: Delegate may use shared connections, computed at call time.
- Test: `tests/test_shared_connections.py`.

- [ ] Write the failing tests first:
  - `test_own_connection_wins_over_shared`
  - `test_shared_read_runs_as_owner_account`: the provider receives the connection owner's id.
  - `test_read_share_refuses_write`
  - `test_draft_share_runs_draft_without_approval_refuses_send`
  - `test_act_share_asks_approval_never_standing_rule_or_auto_limit`
  - `test_composite_refused_on_shared`
  - `test_appcall_logs_both_people`
  - `test_withdraw_refuses_next_call`
  - `test_shared_view_has_no_secret_or_config`
  - `test_delegate_uses_shared_within_level`
  - `test_employee_needs_agent_permission_too`
- [ ] Implement until they pass; also run the connections, gate, risk, tools and shared-employee tests.
- [ ] Commit with `feat(connections): use a colleague's shared connection within its level`.

### Task 4: Approvals go to the approver

**Files:**
- `connections/models.py` and the next migration: `Approval.connection_id` and `approver_id`.
- `connections/approvals.py`: `create` sets both for shared connections; `decide` and `get` for the approver; `grant_rule` refused on shared cards; `token_decide` and `_token_reason` refuse when `approver_id != requester`.
- `connections/approval_routes.py`:
  - list, count and get become `owner_id == me OR approver_id == me`;
  - decide requires the approver for shared cards;
  - `_still_reaches` is bypassed for the approver, but the requester's reach is re-checked;
  - the agent name stays visible to the approver;
  - no decline-reason memory for shared cards.
- `connections/executor.py`: pinned connection; share re-checked at run time; provider called as the connection owner.
- `home/routes.py`: counts and attention items for approvers.
- `public_api/routes_activity.py`, `outside/routes.py`, `account_mcp.py`: refuse the requester's decide.
- `orgs/shares.withdraw`: for connections, expire affected cards and stop jobs waiting on them (`assistant/runtime.py`).
- Test: `tests/test_shared_connection_approvals.py`.

- [ ] Write the failing tests first:
  - `test_card_goes_to_named_approver_else_owner`
  - `test_requester_cannot_decide_shared_card_studio_or_token`
  - `test_always_allow_refused_on_shared`
  - `test_approver_without_agent_reach_can_decide`
  - `test_executor_rechecks_share_and_runs_as_owner`
  - `test_withdraw_expires_cards_and_stops_jobs`
  - `test_level_drop_after_card_refuses_run`
  - `test_decline_writes_no_memory`
  - `test_home_counts_for_approver`
- [ ] Implement until they pass; also run the approvals, gateway, in-app approvals, public API approve and home tests.
- [ ] Commit with `feat(approvals): actions on a shared connection go to its approver`.

### Task 5: Studio

**Files:**
- Memory page:
  - `Share` on eligible facts (organisation or department);
  - a `Shared with you` section;
  - shared facts marked on the owner's list.
- Connections page:
  - a Share dialog per connection (audience, level, `Who approves actions`);
  - a `Shared with you` section;
  - the owner's view of calls made through shared connections, with who did them.
- Approvals:
  - the card line for the approver;
  - no "always allow" choice on shared cards;
  - the requester's waiting line.
- Tests: `apps/studio/tests/shared-memory-connections.test.tsx`.

- [ ] Write failing tests for the extracted logic and exact copy.
- [ ] Implement, then run focused vitest and `scripts/check ui` with Node 24.
- [ ] Commit with `feat(studio): share memory facts and app connections`.

### Task 6: Sweep and docs

- Extend `tests/test_route_sweep.py` for the new memory and connection share routes and lists:
  - check them as a stranger, a colleague without a share, a colleague with a share, and the approver;
  - no 2xx response leaks connection secrets or config, unshared facts, or another person's approval content beyond what the approver needs.
- Add `/v1` and `/mcp` checks that memory stays unexposed and connection lists stay own-only.
- Docs:
  - `docs/guide.md` sections "Sharing a memory fact" and "Sharing an app connection";
  - the levels doc status;
  - the `CLAUDE.md` Levels line.
- [ ] Commit with `test(orgs): sweep shared memory and connections; docs: plan 4`. The controller runs the full `scripts/check` under `caffeinate -i`.

## Rulings made while writing this plan

- **A person's own connection always wins over a shared one** (spec: "uses Rahul's own connections by default"). If several connections are shared, the oldest share wins.
- **Drafts ask the person, acts ask the approver** (amended in Task 4: drafts first ran without approval, which made a shared connection more permissive than one's own). Draft actions come from a config list, so publishing writes can't slip in.
- **Shared connections are usable by the person's Delegate and AI employees,** within the level. Permission is computed at call time.
- **Editing a shared fact keeps the share.** Colleagues read the current text.
- **No person audience** for facts or connections in this plan.
