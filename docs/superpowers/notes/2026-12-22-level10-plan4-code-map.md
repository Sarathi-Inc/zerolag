# Level 10 plan 4 code map: memory sharing and shared app connections

Paths: `Z` = services/zerolag/zerolag, `T` = services/zerolag/tests, `S` = apps/studio. Main a671fefc.

## 0. Share substrate (Z/orgs)
- `Share` (`orgs/models.py:98-131`).
  - The `kind` CHECK allows only `('agent','skill')` (`ck_shares_kind`); the `level` CHECK allows only `('use','edit')`.
  - `audience_kind` is organisation, department or person; a person audience must be at edit level (`ck_shares_person_edit`).
  - There's no approver or allowed-actions column. The unique key is `(kind, thing_id, audience_kind, audience_id)`.
  - Migrations end at 0075. Plan 3, in a parallel session, uses 0076–0077, so renumber at merge. Share constraints are pinned in `T/test_migrations.py:1436-1570`.
- `access.py`:
  - `_live(kind)` (`:30-39`) knows only agent and skill; anything else returns `false()`.
  - `_reaching(user, kind)` (`:42-73`) is kind-agnostic: org, department or person audience, same organisation as the owner, read on every call.
  - `_RANK` and `_COVERS` (`:23-25`) cover use and edit only. `_shared_level` (`:76`) and `visible_ids` (`:85`) index `_RANK[s.level]`, which raises KeyError on a new level.
  - `can()` (`:119-133`) and `share_level()` (`:96`).
- `shares.py`:
  - `_owns` (`:25`) returns False for unknown kinds.
  - `share()` (`:43`) rejects levels other than use and edit, and maps the default department to the organisation.
  - `_share_with_person` (`:93`) handles agent and skill only.
  - `withdraw` (`:155`) stops jobs only when kind is agent.
  - Also here: `leave`, `_audience`, `shares_of`.
- `orgs/share_routes.py`: agent shares `:170-239`, skill shares `:407-`, generic `DELETE /api/shares/{share_id}` (`:229`).
- `employees/who.py`: `refusal()` is the "no longer reaches" check that the approval routes call.

## 1. Memory (Z/memory)
- `Memory` (`models.py:57-119`):
  - keyed by `owner_id`; `scope` and `scope_ref` are unused;
  - `applies_to` is always, `agent:<id>` or `task:<id>`;
  - `status` is active, waiting, rejected or closed; `basis` is stated or inferred;
  - also `sensitive`, `source_kind`, `source_agent_id`, `locked`, `expires_at`, `replaces_id`, `removes_id`, `closes`, `related_id`.
  - `MemoryEvent` has the `EVENTS` CHECK at `:23`; new events need a migration.
  - `MemoryUse(memory_id, job_id, how)` drives the page's `used_by`.
- Store (`store.py`):
  - every operation goes through `_owned(db, owner_id, id)` (`:124`) with a lock;
  - `save :285`, `forget :447`, `approve :562` (waiting→active), `reject :635`, `delete :650`, `edit :687` (sets `locked`, rewrites the text in place), `pin :711`, `add :732`, `delete_all :761`, `set_enabled :818`, `expire :830`;
  - `_purge :176` hard-deletes; shares have no FK, so `_live` handles orphans.
- Recall (`recall.py`):
  - `_visible(owner_id, agent_id, now)` (`:23`) keeps owner, active, unexpired, and `applies_to in (always, agent:<id>)`;
  - `select_for_block :67`, `about_block :101` (records `MemoryUse how=block`), `search ~:125` (hybrid RRF; `include_history` stays owner-only);
  - the header is "Facts about the person". `_line` escapes `<`.
- Prompt entry point, the only one: `assistant/tools.py:513 with_memory` → `memory/tools.py:407 prompt_additions` (gated by `_state`) → `recall.about_block(ctx.owner_id, ctx.agent_id)`.
  - Used by Delegate and AI employees, including shared-employee runs, where `ctx.owner_id` is the person.
  - `memory_search` (`memory/tools.py:~320`) calls `recall.search`.
  - `_state` (`memory/tools.py:175-188`) returns None when memory is off, or the thread is private, outside or a helper thread.
  - The builder and deployed agents never read the `Memory` table.
- Routes (`routes.py`, all `Owner`-scoped):
  - list `:175`, add `:201`, export `:212`, PATCH `:265`, DELETE `:282`, undo `:288`, approve `:294`, reject `:300`, DELETE all `:306`;
  - sweep entries are at `T/test_route_sweep.py:970-974`.
- Upkeep (`upkeep.py`) merges or closes the owner's pairs. `history.py` is owner-only.
- Leak spots if shared rows are added naively:
  - `search()` returns `agent: <owner's agent title>`;
  - `MemoryUse` rows for colleagues' jobs would appear in the owner's `used_by` (`routes.py:79-120`).

## 2. App connections (Z/connections)
- Models (`models.py`):
  - `Connection :34` (owner_id, provider composio/http/mcp, app, label, provider_ref, status, config, secret_ciphertext);
  - `AgentAppPermission(agent_id, app, actions)`;
  - `AppCall :67` (owner_id = the person, agent_id, token_id, app, action, risk, outcome, hashed args, rule_id; no connection id);
  - `Approval :98` (owner_id, agent_id, token_id, handoff_id, requested_by, status, dedupe_key, expires_at, decided_via);
  - `ApprovalItem :151` (app, action, risk read/write/send/delete/pay, encrypted args and result);
  - `StandingPermission` (owner_id, agent_id, app, action, scope).
- `service.connection_for(db, owner_id, app)` (`service.py:55`) returns the owner's own connection. It has 6 callers: `tools.py:383` app_actions, `tools.py:658` _gate, `executor.py:125`, `approval_routes.py:351` _schema_for, `composite.py:343`, `employees/routines.py:259`. `apps_list` (`tools.py:282-350`) lists own connections.
- Gate order (`tools.py:_gate :637`, `app_run :711`):
  1. action-name regex;
  2. reserved apps;
  3. a helper token with no agent is refused;
  4. `_agent_may_use(token.owner_id, agent_id, app, action) :233`;
  5. own connection plus `refusal_for`;
  6. the provider action entry, then `classify()` risk;
  7. `_admit` rate limit;
  8. `gate.decide`;
  9. run, or `_ask` (approval).

  `gate.decide`: helper → ask; read → run; write without a standing rule → ask. Standing rules key on `(token.owner_id, agent)`, and the daily auto-limit is per person.
- Risk: `risk.py:classify` combines the hint, a name regex and `config/app_risk.yaml`. There's no `draft` class; `GMAIL_CREATE_EMAIL_DRAFT: write` and `GMAIL_SEND_DRAFT: send`. Unknown actions count as write.
- Composites (`composite.py`, Drive filing) call `connection_for(owner_id, GMAIL)` and `provider.upload_file(owner_id, …)` internally.
- Approvals are keyed by `Approval.owner_id` = the requester. These must learn about an approver:
  - `approvals.create :271` (lock, dedupe, caps, helper queue keyed `(owner_id, agent_id)`);
  - `decide :438`, `get_for_owner` and `get_for_agent :379-391`, `token_decide :656`, `_token_reason :619`, `grant_rule :796`;
  - `approval_routes._listed :248`, `list_approvals :259`, `count_pending :290`, `get_approval :310`, screenshot, `decide :372`, `_still_reaches :439` (`who.refusal`);
  - `home/routes.py:176,191,301,469-492`;
  - `public_api/routes_activity.py:169` (`/v1/approvals`);
  - `assistant/runtime.py:1513 _expire_job_approvals` and `stop_jobs_out_of_reach :922`;
  - `connections/tools.py:approval_status :979` (the requester polls; keep it keyed on the requester).
- Executor (`executor.py:_run_item :108`):
  - it re-resolves `connection_for(who.owner_id)`;
  - `app_tools.execute(sm, who.owner_id, conn, …)` passes the PERSON to providers keyed by the connection owner (Composio `zl_{owner_id}` at `composio.py:100,231`; custom `_find(owner_id, app)` at `custom.py:309-321`). A shared connection must pass `conn.owner_id`. Same for `_list_actions` (`tools.py:358`, cache key `(owner_id, provider, app)`);
  - `record_app_call :484` and ToolEvent use `who.owner_id`.
- Studio connection routes (`routes.py`) use OwnerScope; `_dto :61` never includes secrets.
- Delegate: `assistant/identity.py:_sync_app_permissions :70` grants Delegate the owned apps. Builder: `builder/tools.py:799,850` list the owner's own apps.

## 3. /v1 and /mcp
- Memory isn't exposed on `/v1` or `/mcp`.
- Connections:
  - `routes_activity.py:243-273` and `account_mcp.py:456-461` list own connections only;
  - `routes_admin.py:~180-250` handles connection requests (own only).
- `/v1/approvals` is owner-filtered.
- `routes_approve.py` → `approvals.token_decide`: a requester's approve token could answer their own card. That must be refused when `approver_id` is set. The same applies to `outside/routes.py:454-475` and `account_mcp.py:779`.
- `approval_routes.session_only :55` blocks bearer access.

## 4. Studio (S)
- Memory: `app/(studio)/memory/page.tsx`, `components/studio/memory/{memory-list,memory-item,memory-waiting,memory-settings,memory-message}.tsx`, `lib/memory.ts`.
- Connections: `components/studio/connections/{connections-page,custom-dialog,connection-request,logins}.tsx`, `lib/connections.ts`.
- Approvals: `components/studio/approvals/{approval-card,approval-list,agent-approvals,always-allowed,token-requests}.tsx`, `lib/approvals.ts`. `approval-card.tsx` has `RequestedBy :169`, `ChainLine`, `DecidedVia` and `AlwaysAllowChoice :443`.
- Share dialogs to reuse: `components/studio/share-dialog.tsx`, and `components/studio/skills/skill-share-dialog.tsx` (simplest).

## 5. Tests pinning current behaviour (T)
- Memory: `test_memory_{recall,jobs,store,routes,acceptance,upkeep,history,corrections,models}.py`.
- Connections: `test_connections_{tools,gate,risk,scopes,routes,base,composio,custom}.py`.
- Approvals: `test_approvals_{service,routes,gateway}.py`, `test_helper_approvals.py`, `test_in_app_approvals.py`, `test_public_api_approve.py`, `test_level8_gate.py`, `test_home_routes.py`.
- Shared runs: `test_shared_employee_runs.py` (`test_run_uses_persons_connection_not_owners :246`), `test_shared_access_ends.py`, `test_shared_feedback.py`.
- Shares: `test_orgs_access.py`, `test_orgs_shares.py`, `test_share_routes.py`, `test_migrations.py`.
- Route sweep: `ISOLATION_CASES :822` (every parametrised route needs one), `test_route_sweep_isolation_same_org :1069`, `SHARED_USE_ALLOWED :1100`, `OPENED_FOR_USE`, `PRIVATE :1256`, `EDITOR_ALLOWED`. Setups at `_create_memory :533`, `_create_connection :115`, `_create_approval :132`.

## 6. Risks
1. **Approver checks:** `decide`, `token_decide` and `grant_rule` all gate on `owner_id`. A requester's token must not answer a card routed to an approver. "Always allow" (standing rules) and the auto-limit must never apply to a shared connection.
2. **Executor identity:** pass the connection owner to providers; pin the connection on the approval; re-check the share at run time.
3. **`_still_reaches`:** it blocks a colleague approver who doesn't reach the requester's agent. Bypass it for approver-routed cards, and keep the agent name visible to the approver.
4. **Withdraw:** it must expire waiting approvals and stop jobs waiting on them (`shares.withdraw` only stops agent jobs).
5. **Read results:** they land in the person's run steps and their `ApprovalItem.result_json`, by design. `AppCall` stores hashes only. Feedback must not forward a shared-connection step's data. Decline-reason memory extraction must be skipped for shared cards.
6. **Shared views:** build them from a small dict, never from `_dto` of another owner's row. `config` can hold addresses.
7. **Delegate:** it has no `AgentAppPermission` rows for shared apps. Compute them from the share; don't use `actions=None` (that means every read).
8. **Level checks:** check `risk in allowed_for(level)` before an approval is created and again at execution, from a fresh `Share` read (the action cache has a 5-minute TTL).
9. **Shared facts:**
   - only stated, active, owner-confirmed, non-sensitive facts with `applies_to='always'`;
   - not on helper or outside threads;
   - keep the `<` escaping, a provenance label and a capped budget;
   - only inside `with_memory`;
   - delete, forget, expire, upkeep and edit all change availability.
10. **`MemoryUse` for shared rows:** skip it, or hide colleagues' uses from the owner's `used_by`.
11. **`AppCall.owner_id`:** keep it as the doer; add the connection owner as a separate column.
12. **Share constraints:** a migration must widen the kind and level checks; `ck_shares_person_edit` stays for agent and skill. `approver_id` and allowed actions go on `Share` (nullable, connection only) or in a side table.
