# Smarter approvals Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** "Always allow" rules scoped to what a call does (SQL statement + table + project; send
recipients), a floor of actions that always ask, a daily limit per agent, and one gate for
`app_run` and `app_propose`.

**Architecture:** SQL is parsed with libpg_query (pgparse) into a `SqlCall`; a pure `scopes`
module turns a call into its possible rule scopes, sentences and recipient list; a new
`connections/gate.py` decides run-or-ask for every app call, using scoped rules in
`standing_permissions` and a rolling 24-hour count of `app_calls.outcome = 'auto_approved'`. Studio
shows each rule as a server-built sentence.

**Tech Stack:** FastAPI, SQLAlchemy async, Alembic, Postgres; pgparse (BSD-3-Clause, libpg_query);
Next.js Studio (`apps/studio`, read `apps/studio/AGENTS.md` first), vitest, Playwright.

**Spec:** `docs/superpowers/specs/2026-12-18-smarter-approvals-design.md` (approved 2026-12-18).

## Global Constraints

- Dependencies must be open source with a permissive licence. pglast and pg_query are GPL-3.0: never add them. pgparse is BSD-3-Clause.
- If pgparse can't be used (API, wheels, image build), **stop and ask the owner** before switching to sqlglot.
- Fail closed: any parse error, checker error, unknown statement, or missing recipient means the call asks (SQL → risk `delete`).
- A rule's scope comes from the stored approval item (after owner edits) plus the owner's `choice`, never from client-sent scope values.
- Delete and pay never run without a card; browser steps, knowledge saves, Delegate over a personal token (`OUTSIDE_DELEGATE`), collaborators' tests (`_helper`) and dev tokens (`agent_id is None`) never use rules — as today.
- Daily limit: default **200**, range **0 to 2,000**, rolling 24 hours, per agent, counts `auto_approved` calls; applies to old `any` rules too; reads don't count.
- Exact copy: `Daily limit of {n} automatic actions reached.` · `This can't be always allowed, because Zerolag can't tell who it reaches.` · old broad send rules read `… to anyone` with hint `Remove and re-allow to narrow it.` · destructive reasons: `Deletes rows.`, `Changes the table's structure.`, `Updates rows without naming which ones.`, `Changes permissions.`, `Zerolag couldn't fully check this query.`
- Denied SQL names: `auth`, `vault`, `pgsodium`, `pg_authid`, `pg_shadow`, `pg_user_mappings`, `pg_stat_activity`, `storage`.
- Errors shown to people are plain sentences; never leak keys, URLs or headers.
- A request's writes commit before its response (`tests/test_commit_before_response.py`).
- Product name "Zerolag"; inside an agent's workspace it says "agent"/"employee" as today. Don't hard-code example names from conversations in product code (config entries for real Composio actions are fine).
- Conventional Commits ending with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Work in a worktree under `.worktrees/smarter-approvals`. Checks: `scripts/check` (needs `docker compose -p zerolag up -d testdb`).

## Review Focus

1. Recipient args arrive as `"Alice <alice@acme.com>"`, `"a@x.com, b@y.com"`, lists, mixed case, blanks → normalised to bare lower-case addresses; blanks dropped; a value with no `@` (email kind) makes the call not match. (Task 2 tests.)
2. A SQL rule's project: a call with no `ref`, or a different `ref`, never matches; quoted `"Leads"` and `leads` are different tables; `leads` and `public.leads` are the same. (Tasks 1–2 tests.)
3. Exactly at the limit (count == limit) the call asks; limit 0 means every rule-matched call asks. (Task 4 test.)
4. Deleting an agent removes its rules under the new surrogate key (`approvals.forget_agent`). (Task 3 test.)
5. Old Studio clients posting `always_allow: ["<item_id>"]` keep working (treated as the item's default choice). (Task 6 test.)

---

## File structure

| File | Responsibility |
|---|---|
| `services/zerolag/zerolag/connections/sql_risk.py` | + `classify_sql` (parse tree → `SqlCall`); `read_only_sql` stays |
| `services/zerolag/zerolag/connections/risk.py` | `call_risk` uses `classify_sql`; config loaders for new keys |
| `services/zerolag/zerolag/connections/scopes.py` (new) | pure: recipients of a call, scope options + sentences for a card, rule matching |
| `services/zerolag/zerolag/connections/gate.py` (new) | `decide()`: floor, rules, draft lookup, daily limit |
| `services/zerolag/zerolag/connections/approvals.py` | rules storage: grant/revoke/list with scopes |
| `services/zerolag/zerolag/connections/tools.py` | `app_run`, `app_propose`, `app_actions` use the gate / steering |
| `services/zerolag/zerolag/connections/approval_routes.py` | decision body, item DTO options, permissions list/revoke, limit endpoints |
| `services/zerolag/zerolag/connections/models.py`, `builder/models.py` | columns |
| `services/zerolag/migrations/versions/00NN_scoped_rules.py` (new) | migration |
| `config/app_risk.yaml` | `recipients`, `resolve_recipients`, `unscoped_sends`, `prefer`, `free_mail_domains` |
| `apps/studio/lib/approvals.ts`, `components/studio/approvals/{approval-card,always-allowed,agent-approvals}.tsx` | card choices, rule list, limit setting |
| `docs/guide.md` | approvals section |

---

### Task 1: SQL classification from a real parse

**Files:**
- Modify: `services/zerolag/pyproject.toml` (add `pgparse>=1.0.3,<2`), `uv.lock`
- Modify: `services/zerolag/zerolag/connections/sql_risk.py`, `services/zerolag/zerolag/connections/risk.py`
- Test: `services/zerolag/tests/test_sql_risk.py`, `services/zerolag/tests/test_connections_risk.py`

**Interfaces:**
- Produces:
  - `SqlKind = Literal["read", "insert", "upsert", "update", "destructive"]`
  - `@dataclass(frozen=True) class SqlCall: kind: SqlKind; table: str | None; why: str` — `table` is `schema.name` (unquoted names lower-cased, quoted kept as written; unqualified → `public`); `why` is one of the Global Constraints reason sentences when destructive, `""` otherwise.
  - `classify_sql(text: object) -> SqlCall` in `sql_risk.py`
  - `sql_call(app: str, action: str, args: dict) -> SqlCall | None` in `risk.py` (None when the action isn't in `sql_actions`)
  - `call_risk(...)` unchanged signature: read → `read`; insert/upsert/update → `write`; destructive → `delete`.

- [ ] **Step 1: Verify pgparse.** In the worktree: `cd services/zerolag && uv add 'pgparse>=1.0.3,<2'`, then `uv run python -c "import pgparse; print(pgparse.parse('select 1'))"`. Confirm it returns libpg_query's parse tree (JSON/dict with `stmts`) and that `docker compose -p zerolag build api` succeeds. If either fails, **stop and ask the owner** (Global Constraints).

- [ ] **Step 2: Write failing tests** in `test_sql_risk.py`:

```python
@pytest.mark.parametrize("sql,kind,table", [
    ("select * from leads where id = 1", "read", None),
    ("insert into leads (name) values ('a')", "insert", "public.leads"),
    ("insert into public.leads (name) values ('a') returning id", "insert", "public.leads"),
    ("insert into leads (id,name) values (1,'a') on conflict do nothing", "insert", "public.leads"),
    ("insert into leads (id,name) values (1,'a') on conflict (id) do update set name = excluded.name", "upsert", "public.leads"),
    ("update leads set status = 'won' where id = 42", "update", "public.leads"),
    ("update leads set s = 'x' where email = 'a@b.c' and status = 'open'", "update", "public.leads"),
    ("update leads set s = 'x' where id in (1, 2, 3)", "update", "public.leads"),
    ('insert into "Leads" (a) values (1)', "insert", "public.Leads"),
    ("select count(*) from leads;  ", "read", None),
])
def test_classify_sql_allowed(sql, kind, table): ...

@pytest.mark.parametrize("sql,why", [
    ("delete from leads where id = 1", "Deletes rows."),
    ("truncate leads", "Deletes rows."),
    ("drop table leads", "Changes the table's structure."),
    ("alter table leads add column x int", "Changes the table's structure."),
    ("create table x (a int)", "Changes the table's structure."),
    ("grant select on leads to anon", "Changes permissions."),
    ("update leads set s = 'x'", "Updates rows without naming which ones."),
    ("update leads set s = 'x' where true", "Updates rows without naming which ones."),
    ("update leads set s = 'x' where 1 = 1", "Updates rows without naming which ones."),
    ("update leads set s = 'x' where id > 0", "Updates rows without naming which ones."),
    ("update leads set s = 'x' where id = 1 or true", "Updates rows without naming which ones."),
    ("update leads set s = 'x' from other where other.id = leads.id", "Updates rows without naming which ones."),
    ("commit; drop schema public cascade", "Zerolag couldn't fully check this query."),
    ("with x as (delete from invoices returning *) insert into log select * from x", "Zerolag couldn't fully check this query."),
    ("insert into leads (a) select set_config('role','postgres',false)", "Zerolag couldn't fully check this query."),
    ("insert into leads (a) values (wipe_everything())", "Zerolag couldn't fully check this query."),
    ("select * from leads for update", "Zerolag couldn't fully check this query."),
    ("select * into newt from leads", "Zerolag couldn't fully check this query."),
    ("do $$ begin delete from leads; end $$", "Zerolag couldn't fully check this query."),
    ("insert into auth.users (id) values (1)", "Zerolag couldn't fully check this query."),
    ('insert into "storage"."objects" (id) values (1)', "Zerolag couldn't fully check this query."),
    ("select * from vault.secrets", "Zerolag couldn't fully check this query."),
    ("insert into pg_catalog.pg_class (x) values (1)", "Zerolag couldn't fully check this query."),
    ("copy leads to program 'curl x'", "Zerolag couldn't fully check this query."),
    ("set role postgres", "Zerolag couldn't fully check this query."),
    ("not sql at all", "Zerolag couldn't fully check this query."),
    ("", "Zerolag couldn't fully check this query."),
    (None, "Zerolag couldn't fully check this query."),
])
def test_classify_sql_destructive(sql, why):
    call = classify_sql(sql)
    assert call.kind == "destructive" and call.why == why
```

Plus `test_read_only_sql_never_wider_than_parse`: every query in the existing read corpus that `read_only_sql` accepts also classifies `read`. And in `test_connections_risk.py`: `call_risk` maps the three groups (`read`/`write`/`delete`) for `SUPABASE_BETA_RUN_SQL_QUERY` with `args={"ref": "p1", "query": ...}`.

- [ ] **Step 3: Run** `cd services/zerolag && uv run pytest tests/test_sql_risk.py tests/test_connections_risk.py -q` — Expected: FAIL (`classify_sql` not defined).

- [ ] **Step 4: Implement `classify_sql`** following the spec's rules 1–6 in order: walk the whole parse tree (every node, CTEs, subqueries, `RETURNING`, `VALUES`); a nested non-`SelectStmt` statement, a `FuncCall` whose (unqualified) name isn't in `_FUNCTIONS`, any qualified function name, a `RangeVar` in a denied or `pg_*`/`information_schema` schema or named a denied name, `lockingClause`, `intoClause` → destructive with "couldn't fully check". "Pins rows": the `WHERE` is an `A_Expr`/`BoolExpr(AND)` chain in which at least one conjunct is `column = constant` or `column IN (constant list)`, and no conjunct is an `OR` containing a constant-true. Text over 50,000 chars → destructive. A query `read_only_sql` accepts must also parse as read, else destructive. `sql_call` reads the arg named in `sql_actions`; `call_risk` maps as in Interfaces.

- [ ] **Step 5: Run** the same command — Expected: PASS. Also `uv run pytest tests/test_connections_tools.py -q` (existing behaviour of SQL reads unchanged).

- [ ] **Step 6: Commit** `feat(connections): classify SQL calls from a real Postgres parse`

---

### Task 2: Scopes — recipients, rule options, sentences, matching

**Files:**
- Modify: `config/app_risk.yaml`, `services/zerolag/zerolag/connections/risk.py` (loaders)
- Create: `services/zerolag/zerolag/connections/scopes.py`
- Test: `services/zerolag/tests/test_connections_scopes.py`

**Interfaces:**
- Consumes: `sql_call` (Task 1).
- Produces (all pure, in `scopes.py`):
  - `ScopeKind = Literal["any", "sql", "recipients"]`
  - `@dataclass(frozen=True) class Scope: kind: ScopeKind; data: dict` — `sql`: `{"project", "statement", "table"}`; `recipients`: exactly one of `{"exact": addr}`, `{"domain": d}`, `{"channel": c}`.
  - `@dataclass(frozen=True) class Option: choice: str; sentence: str; scopes: list[Scope]` — choices: `"default"` (any / SQL), `"exact"`, `"domain"`.
  - `recipients(app, action, args) -> tuple[Literal["email","channel"], list[str]] | None` (None: not a mapped send or nothing found)
  - `options(app, action, risk, args) -> list[Option]` (empty list: can't be always allowed)
  - `blocked_reason(app, action, risk, args) -> str | None` (the sentence shown instead of the checkbox; SQL `why` or the unscoped-send sentence)
  - `matches(scope: Scope, app, action, args, found_recipients: list[str] | None = None) -> bool` — for recipients, `found_recipients` (from a draft lookup) is used when given.
  - `rule_sentence(app, action, scope: Scope) -> str`
  - `is_mapped_send(action) / resolver_for(action) -> dict | None / prefer_for(action) -> str | None`

- [ ] **Step 1: Config.** Add to `config/app_risk.yaml`: `recipients:` (GMAIL_SEND_EMAIL, GMAIL_REPLY_TO_THREAD → email `[recipient_email, cc, bcc, extra_recipients]`; SLACK_SEND_MESSAGE, SLACK_CHAT_POST_MESSAGE → channel `[channel]`; GOOGLECALENDAR_CREATE_EVENT, GOOGLECALENDAR_UPDATE_EVENT → email `[attendees]`), `resolve_recipients:` (GMAIL_SEND_DRAFT → `{read: GMAIL_GET_DRAFT, id_arg: draft_id, kind: email}`), `unscoped_sends: [GOOGLECALENDAR_QUICK_ADD]`, `prefer: {GOOGLECALENDAR_QUICK_ADD: GOOGLECALENDAR_CREATE_EVENT}`, `free_mail_domains: [gmail.com, googlemail.com, outlook.com, hotmail.com, live.com, yahoo.com, icloud.com, me.com, aol.com, proton.me, protonmail.com, gmx.com, zoho.com, yandex.com, mail.com]`. Check every arg and action name against live Composio schemas (`app_actions` on a connected test account, or Composio's docs) and correct them; note any change in the commit message.

- [ ] **Step 2: Failing tests** in `test_connections_scopes.py`:
  - `recipients("gmail","GMAIL_SEND_EMAIL",{"recipient_email":"Alice <ALICE@Acme.com>","cc":"b@acme.com, ","bcc":[],"extra_recipients":["c@acme.com"]}) == ("email", ["alice@acme.com","b@acme.com","c@acme.com"])`
  - `recipients(... {"recipient_email": "not-an-address"})` → `("email", ["not-an-address"])` and `matches` of any rule is False for it.
  - `options` for a SQL insert with `ref="p1"` → one `Option("default", "Always allow inserts into leads", [Scope("sql", {"project":"p1","statement":"insert","table":"public.leads"})])`; upsert → one option with two scopes (insert, update) and sentence `Always allow inserts and updates to rows in leads`; update → `Always allow updates to rows in leads`; SQL with no `ref` → `[]`.
  - `options` for GMAIL_SEND_EMAIL to `a@acme.com, b@acme.com` → `exact` (`Always allow emails to a@acme.com, b@acme.com`, two scopes) and `domain` (`Always allow emails to anyone at acme.com`); to `x@gmail.com` → only `exact`; to two domains → only `exact`. Slack → `exact` with `{"channel": "C1"}`, sentence `Always allow messages to channel C1`.
  - `options` for GOOGLECALENDAR_QUICK_ADD → `[]`, and `blocked_reason` → `This can't be always allowed, because Zerolag can't tell who it reaches.`; destructive SQL → `blocked_reason` is its `why`; a delete/pay action → `[]`.
  - `options` for a non-SQL, non-send write (NOTION_CREATE_NOTION_PAGE) → one `default` option with `Scope("any", {})`.
  - `matches`: sql scope matches same project/table/kind only; `public.leads` vs `leads` equal; `"Leads"` ≠ `leads`; different `ref` → False; destructive never matches; recipients: every recipient must match some scope — test via a helper `all_match(scopes, ...)` exported as `covered(scopes: list[Scope], app, action, args, found=None) -> bool`.
  - `rule_sentence` for an `any` scope on a mapped or unscoped send ends with `to anyone`.

- [ ] **Step 3: Run** `uv run pytest tests/test_connections_scopes.py -q` — Expected: FAIL (module missing).

- [ ] **Step 4: Implement** `scopes.py` and the config loaders in `risk.py` (same `lru_cache`/safe-load pattern as `_load_sql_actions`). App display names in sentences come from the existing Studio-facing naming (keep sentences app-agnostic as above: "emails", "messages to channel", "events with"; calendar: `Always allow events with a@acme.com`). Export `covered` alongside `matches`.

- [ ] **Step 5: Run** — Expected: PASS.

- [ ] **Step 6: Commit** `feat(connections): rule scopes, recipients and sentences for app calls`

---

### Task 3: Storage — scoped rules, limit column, audit link

**Files:**
- Create: `services/zerolag/migrations/versions/00NN_scoped_rules.py` (NN = next free number on `main` at execution; `feat/ai-tool-plan2` claims 0055 — if it has merged, revise from 0055)
- Modify: `services/zerolag/zerolag/connections/models.py`, `services/zerolag/zerolag/builder/models.py`, `services/zerolag/zerolag/connections/approvals.py`
- Test: `services/zerolag/tests/test_approvals_service.py`, `services/zerolag/tests/test_migrations*.py` (whichever file holds migration tests; else add `tests/test_scoped_rules_migration.py`)

**Interfaces:**
- Consumes: `Scope` (Task 2).
- Produces:
  - `StandingPermission`: `id` (String PK, `new_id("spr")`), `owner_id`, `agent_id`, `app`, `action`, `scope_kind` (String, default `"any"`), `scope` (JSONB, default `{}`), `created_at`; unique `(owner_id, agent_id, app, action, scope_kind, scope)` via a `scope_key` String column = sha256 of canonical JSON (unique on owner, agent, app, action, scope_kind, scope_key).
  - `AppCall.rule_id: str | None`; `ApprovalItem.note: str | None`; `Project.auto_daily_limit: int` (default 200, server default `200`, check `0..2000`).
  - In `approvals.py`: `rules_for(db, owner_id, agent_id, app, action) -> list[StandingPermission]`; `grant_rule(db, owner_id, item_id, choice: str = "default", settings=None) -> list[str]` (rule ids; raises `ApprovalError` with existing messages or `MSG_NO_STANDING`/blocked reason); `revoke_rule(db, owner_id, agent_id, rule_id) -> bool`. `allowed_by_standing`, `grant_standing`, `revoke_standing` are removed; login permissions (`use_login:<id>`) keep working as `any` rows with their existing action string. `STANDING_RISKS` unchanged.

- [ ] **Step 1: Failing tests:**
  - `grant_rule` on a SQL insert item creates one `sql` rule with `project/statement/table` from the stored (edited) args; on an item whose args were edited to `delete from leads` raises `ApprovalError("Deletes rows.")`; a client can't pass scope (signature has none).
  - `grant_rule(..., choice="domain")` on `x@gmail.com` raises `ApprovalError` (`MSG_NO_STANDING`).
  - granting the same choice twice creates no duplicate.
  - `forget_agent` removes rules of that agent (Review Focus 4).
  - migration test: rows existing before upgrade become `scope_kind="any"` with an id; an `any` row on `SUPABASE_BETA_RUN_SQL_QUERY` is deleted; `projects.auto_daily_limit` is 200 for existing rows.

- [ ] **Step 2: Run** `uv run pytest tests/test_approvals_service.py -q` (+ migration test) — Expected: FAIL.

- [ ] **Step 3: Implement** the migration (add columns, backfill ids and `scope_key` for `{}`, swap PK, delete `any` rows whose action is in `sql_actions` — read the list from `config/app_risk.yaml` at migration time, falling back to the literal `SUPABASE_BETA_RUN_SQL_QUERY`), the models, and the three functions. `grant_rule` builds scopes with `scopes.options(...)` on the item's final args and picks the option whose `choice` equals `choice` (`"default"` falls back to the first option).

- [ ] **Step 4: Run** the tests — Expected: PASS. Run `uv run alembic upgrade head` against the dev DB copy used by tests (via the test fixture) — no errors.

- [ ] **Step 5: Commit** `feat(approvals): scoped always-allow rules, daily-limit column, rule link on app calls`

---

### Task 4: The gate, used by `app_run`

**Files:**
- Create: `services/zerolag/zerolag/connections/gate.py`
- Modify: `services/zerolag/zerolag/connections/tools.py` (`app_run`, `_audit` gains `rule_id`), `services/zerolag/zerolag/connections/approvals.py` (`ItemIn` gains `note: str | None = None`, stored on the item)
- Test: `services/zerolag/tests/test_connections_gate.py`, `services/zerolag/tests/test_connections_tools.py`

**Interfaces:**
- Consumes: `call_risk`/`sql_call` (1), `scopes.covered`, `scopes.resolver_for` (2), `rules_for`, `Project.auto_daily_limit` (3).
- Produces:
  - `@dataclass(frozen=True) class Decision: run: bool; risk: str; rule_id: str | None = None; note: str | None = None`
  - `async def decide(request, token: ModelToken, gated: _Gated, app: str, action: str, args: dict) -> Decision` in `gate.py`
  - `LIMIT_NOTE = "Daily limit of {n} automatic actions reached."`

- [ ] **Step 1: Failing tests** (`test_connections_gate.py`, using the existing fake provider in `connections/fake.py` and fixtures from `test_connections_tools.py`):
  - read → `run=True`, no rule.
  - write with no rule → `run=False`.
  - SQL insert with a matching `sql` rule → `run=True, rule_id=<id>`; same rule, other project `ref` → `run=False`; destructive SQL with an `any` rule present (inserted directly) → `run=False` (floor).
  - delete/pay with an `any` rule → `run=False`.
  - helper token, `OUTSIDE_DELEGATE` token, dev token (no agent) with matching rule → `run=False`.
  - GMAIL_SEND_EMAIL to `a@acme.com` with a `domain: acme.com` rule → run; to `a@acme.com, z@evil.com` → ask.
  - GMAIL_SEND_DRAFT: fake provider's `GMAIL_GET_DRAFT` returns To `a@acme.com` → run with a domain rule; returns no recipients or errors → ask; the lookup is an extra provider call recorded as a read.
  - limit: agent with `auto_daily_limit=2` and two `auto_approved` app_calls in the last 24h → `run=False, note="Daily limit of 2 automatic actions reached."`; one call 25h old doesn't count; `auto_daily_limit=0` → ask (Review Focus 3).
  - In `test_connections_tools.py`: `app_run` audits `rule_id` on `auto_approved`; a limit-reached card's item has `note` set.

- [ ] **Step 2: Run** `uv run pytest tests/test_connections_gate.py tests/test_connections_tools.py -q` — Expected: FAIL.

- [ ] **Step 3: Implement `decide`**: risk via `call_risk`; return run for `read` (non-helper; helper still asks as today); floor (helper, `OUTSIDE_DELEGATE`, no agent, risk not in `STANDING_RISKS`, browser/knowledge apps) → ask; load `rules_for`; for a resolver action, run the configured read through `execute(...)` and extract recipients (Gmail draft: `To`/`Cc`/`Bcc` headers or the listed fields — pin the shape in a test from the fake); first rule whose scopes `covered(...)` the call wins (`any` covers everything); then the limit count (`app_calls` where agent_id, outcome `auto_approved`, `created_at > now() - 24h`) vs `Project.auto_daily_limit` → ask with `LIMIT_NOTE`. Replace the standing block in `app_run` with `decide`; pass `note` into `ItemIn`; `_audit(..., rule_id=decision.rule_id)`.

- [ ] **Step 4: Run** — Expected: PASS; also `uv run pytest tests/test_approvals_gateway.py tests/test_helper_approvals.py -q` PASS.

- [ ] **Step 5: Commit** `feat(connections): one gate for app calls with scoped rules and a daily limit`

---

### Task 5: `app_propose` through the gate, in order

**Files:**
- Modify: `services/zerolag/zerolag/connections/tools.py` (`app_propose`)
- Test: `services/zerolag/tests/test_connections_tools.py`

**Interfaces:**
- Consumes: `gate.decide` (4).

- [ ] **Step 1: Failing tests:**
  - batch `[SQL select, SQL select]` → both run, no approval (today both ask).
  - batch `[allowed insert, unallowed send]` → insert runs, send waits.
  - batch `[unallowed send, allowed insert]` → both wait in one approval (nothing runs ahead of a waiting call); reads anywhere still run.
  - helper token → everything waits (unchanged).
  - result counts: `{"read_ran": n, "auto_ran": m, "waiting": k}`.

- [ ] **Step 2: Run** `uv run pytest tests/test_connections_tools.py -k propose -q` — Expected: FAIL.

- [ ] **Step 3: Implement:** decide every call in order; reads with `run` go to the read group; a non-read `run` joins the auto group only while no earlier call is waiting, else it becomes an approval item (with its `note`); run reads and auto calls with the existing semaphore and rate-limit accounting (auto calls audited `auto_approved` with `rule_id`); keep the existing result shape plus `auto_ran`.

- [ ] **Step 4: Run** — Expected: PASS.

- [ ] **Step 5: Commit** `fix(connections): batches use the same gate, and allowed actions never run ahead of waiting ones`

---

### Task 6: API — decisions, card options, rule list, limit

**Files:**
- Modify: `services/zerolag/zerolag/connections/approval_routes.py`
- Test: `services/zerolag/tests/test_approvals_routes.py`

**Interfaces:**
- Consumes: `grant_rule`, `revoke_rule`, `rules_for` (3), `scopes.options/blocked_reason/rule_sentence` (2).
- Produces (HTTP):
  - `Decision.always_allow: list[str | AlwaysAllow]`, `class AlwaysAllow(BaseModel): item_id: str; choice: Literal["default","exact","domain"] = "default"` (a bare string = `default`; Review Focus 5).
  - Item DTO gains `always_allow_options: [{"choice", "sentence"}]` (empty when not offered or not an agent's approval), `always_asks: str | None` (blocked reason), `note: str | None`.
  - Permission DTO: `{"id", "app", "action", "sentence", "runs_7d", "broad": bool, "created_at"}` (+ `agent_id`, `agent_name` in the global list; `broad` true for an `any` rule on a mapped/resolved/unscoped send, shown with `Remove and re-allow to narrow it.`); login rules keep their `label` as `sentence`.
  - `DELETE /api/agents/{agent_id}/permissions/{rule_id}` (204/404); old `/{app_slug}/{action}` path kept, removing that action's `any` rules.
  - `GET/PUT /api/agents/{agent_id}/auto-limit` → `{"limit": int}`; PUT body `{"limit": int}` validated 0..2000 (422 plain sentence otherwise). Works for Delegate's agent id.

- [ ] **Step 1: Failing tests:** decision with `[{"item_id", "choice": "domain"}]` creates a domain rule; bare string still works; item DTO for a destructive SQL item has `always_allow_options == []` and `always_asks == "Deletes rows."`; permissions list shows sentence and `runs_7d` counted from `app_calls.rule_id` in the last 7 days; revoke by id; auto-limit GET default 200, PUT 2001 → 422, PUT 50 then GET 50; another owner's agent → 404.

- [ ] **Step 2: Run** `uv run pytest tests/test_approvals_routes.py -q` — Expected: FAIL.

- [ ] **Step 3: Implement** the models, DTO fields (decrypt args once per item, as the DTO already does for `args`), routes. Commit before response (existing `Db` pattern).

- [ ] **Step 4: Run** — Expected: PASS; `uv run pytest tests/test_commit_before_response.py -q` PASS.

- [ ] **Step 5: Commit** `feat(approvals): rule choices on cards, rule sentences and counts, per-agent daily limit`

---

### Task 7: Steering in `app_actions`

**Files:**
- Modify: `services/zerolag/zerolag/connections/tools.py` (`app_actions`, the `app_run` tool description)
- Test: `services/zerolag/tests/test_connections_tools.py`

- [ ] **Step 1: Failing test:** `app_actions` for calendar lists `GOOGLECALENDAR_QUICK_ADD` with `"always_allowable": false, "prefer": "GOOGLECALENDAR_CREATE_EVENT"`; a mapped send has `"always_allowable": true`; delete/pay → false; the `app_run` description contains `prefer the action named in "prefer"`.

- [ ] **Step 2: Run** `uv run pytest tests/test_connections_tools.py -k app_actions -q` — Expected: FAIL.

- [ ] **Step 3: Implement:** per action `always_allowable = risk in STANDING_RISKS and action not in unscoped_sends`, `prefer = scopes.prefer_for(name)` when set; append one sentence to the `app_run` description: `Some actions can't be always allowed by the owner and will ask every time; when an action lists "prefer", prefer the action named in "prefer".`

- [ ] **Step 4: Run** — Expected: PASS. Because a tool description changed, run the builder evals only if the builder prompt changed (it doesn't); note in the commit that agent-facing tool text changed.

- [ ] **Step 5: Commit** `feat(connections): app_actions says which actions can be always allowed and what to prefer`

---

### Task 8: Studio — card choices, rule list, daily limit

**Files:**
- Modify: `apps/studio/lib/approvals.ts`, `apps/studio/components/studio/approvals/approval-card.tsx`, `apps/studio/components/studio/approvals/always-allowed.tsx`, `apps/studio/components/studio/approvals/agent-approvals.tsx`
- Test: `apps/studio/tests/approvals.test.ts`, `apps/studio/e2e/global-pages.spec.ts` (existing "Always allowed" heading test)

**Interfaces:**
- Consumes: HTTP shapes from Task 6.
- Produces: `canAlwaysAllow` replaced by `item.always_allow_options.length > 0`; `revokePermission(agentId, ruleId)`; `getAutoLimit(agentId)`, `setAutoLimit(agentId, n)`; decision payload `always_allow: {item_id, choice}[]`.

- [ ] **Step 1: Failing unit tests** in `tests/approvals.test.ts`: payload builder sends `{item_id, choice}`; with two options the default selection is `exact`; `permissionText` returns `sentence`; broad rules render the hint `Remove and re-allow to narrow it.`

- [ ] **Step 2: Run** `cd apps/studio && npx vitest run tests/approvals.test.ts` (Node 24) — Expected: FAIL.

- [ ] **Step 3: Implement:**
  - Card: one option → checkbox labelled with its sentence + ` for this agent`; two options → checkbox then two radio choices (sentences), `exact` preselected; `always_asks` → a muted line with that sentence and no checkbox; `note` → a line above the item.
  - Always allowed list: each rule's sentence, `Ran once this week` / `Ran {n} times this week` (omit when 0), Remove by rule id; broad rules show the hint.
  - Employee/agent Approvals page and Delegate's group on the global page: a number field `Automatic actions per day` (0–2,000) saving with `setAutoLimit`, plain-sentence error on failure.
  - Minor layout choices within the existing card are the implementer's call (pre-approved UI latitude); list them in the summary.

- [ ] **Step 4: Run** `npx vitest run tests/approvals.test.ts && npm run lint && npm run typecheck` — Expected: PASS.

- [ ] **Step 5: Commit** `feat(studio): narrow always-allow choices, rule sentences, daily limit setting`

---

### Task 9: Docs and full check

**Files:**
- Modify: `docs/guide.md` (approvals section), `services/zerolag/zerolag/connections/approvals.py` module docstring, `services/zerolag/zerolag/connections/sql_risk.py` module docstring

- [ ] **Step 1:** Update `docs/guide.md`: how SQL calls are judged (read / insert / update / always asks, with the reasons), narrow rules for SQL and sends, draft lookup, unscoped sends and `prefer`, the daily limit and where to set it, and that a per-agent database login is the planned next step.
- [ ] **Step 2: Run** `docker compose -p zerolag up -d testdb && scripts/check` — Expected: all green (ruff, format, service tests, template tests, Studio lint/typecheck/tests).
- [ ] **Step 3: Manual check** with the stack up (`docker compose -p zerolag up -d --build`): an employee with Supabase runs a `SELECT` in a batch without a card; an insert asks with "Always allow inserts into <table>"; after ticking, the next insert runs and shows `Ran once this week`; a `delete` asks with "Deletes rows." and no checkbox.
- [ ] **Step 4: Commit** `docs: smarter approvals in the guide`
