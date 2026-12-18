# Smarter approvals: narrow "always allow" rules — design

Status: draft for the owner's review (2026-12-18).

## Why

Owners want AI employees to run on their own, and only critical business actions to wait for
them. Today the opposite happens with Supabase: every SQL write is a card, and "Always allow"
isn't even offered.

What the code does today:

- `SUPABASE_BETA_RUN_SQL_QUERY` is one action for any SQL. Composio tags it `destructiveHint`, so
  `classify` (`connections/risk.py`) gives it **delete**. A clearly read-only query runs as a read
  (`sql_risk.read_only_sql`, design `2026-12-17-read-only-sql-design.md`); every other query is
  **delete**, and delete can never be always allowed (`approvals.STANDING_RISKS`). So no SQL write
  can ever run without a card.
- A standing permission ("always allow") is keyed on employee + app + action only
  (`standing_permissions`). For one-thing actions that is fine; for "send email" it means "send any
  email to anyone", the usual way a tricked agent leaks data.
- `app_propose` (several actions at once) never calls `call_risk` or `allowed_by_standing`: a
  read-only `SELECT` in a batch waits for approval, and always-allowed actions in a batch wait too.

Research (2026-12-18, coding agents, database MCP servers, agent frameworks) agrees on the way out:
remembered approvals scoped to **what the call does**, a floor of actions that always ask, a real
parser instead of patterns (every regex-based allowlist got CVEs), limits over time, and enforcement
in the gateway, never in the agent.

## Goals

1. An owner can let an employee do **routine SQL writes** without asking: inserts into a named
   table, and updates of specific rows in a named table.
2. **Destructive SQL always asks**: deletes, structure changes, permission changes, updates without
   a pinpointing `WHERE`, and anything the checker can't fully understand.
3. "Always allow" for a **send** is scoped to **who it goes to** (an exact address or channel, or a
   company email domain). A send to anyone else asks.
4. Each employee has a **daily limit** on actions that run without asking; past it, cards come back.
5. One gate decides for single calls (`app_run`) and batches (`app_propose`) alike.
6. Every rule reads as one sentence on the card and on the Always allowed page.

## Non-goals

- A per-employee database login (`SET LOCAL ROLE`), the only defence against triggers and
  side-effecting functions in the owner's own database. Next step, after a test of what Composio's
  Supabase connection allows (read-only endpoint, `SET ROLE`).
- Tracking where each value came from (CaMeL-style data flow). An injected "post this to #general"
  where #general is allowed still goes through.
- Conditions on arbitrary arguments for every app (approach C).
- Rules that try a while in log-only mode before they apply.
- Changes to Delegate over a personal token, collaborators' tests or dev tokens: they keep never
  using standing permissions.
- Dry-running a write to count affected rows (Composio runs the SQL, not Zerolag).

## Anti-goals

- A destructive statement ever running without a card, through any rule, batch, edit or limit.
- A rule wider than the sentence the owner ticked.
- A rule whose scope comes from the agent or the browser instead of the stored approval item.
- Breaking today's autonomy for owners who rely on existing always-allow rules.

## Constraints

- Open-source dependencies with permissive licences. **pglast and pg_query are GPL-3.0**: not
  usable. Candidates: **pgparse** (BSD-3-Clause, wraps libpg_query, the real Postgres parser;
  wheels for linux x86_64/aarch64 and macOS arm64, v1.0.3, March 2026) or **sqlglot** (MIT, not the
  Postgres parser).
- Tool results are untrusted data; only the owner, in Studio, creates rules.
- A request's writes commit before its response; errors are plain sentences.
- `config/app_risk.yaml` stays the one place for per-action facts.

## Approaches (decided 2026-12-18)

- **A. Narrow rules for SQL only; sends keep employee + app + action.** Smallest. Leaves "send any
  email to anyone" open. 6/10.
- **B. SQL statement + table rules, and recipient rules for sends (chosen).** Closes the
  destructive-SQL and send-anywhere paths, keeps every rule one sentence. Gaps: leaks to an allowed
  place, sends from apps with no recipient mapping, side effects inside the owner's database. 8/10.
- **C. Conditions on any argument for every app.** Most flexible, hardest to read on a card, small
  safety gain over B. 5/10.

## Design

### 1. SQL is classified from a real parse

`connections/sql_risk.py` gains `classify_sql(text) -> SqlCall`, using **pgparse** (libpg_query).
`SqlCall` is `kind` (`read` | `insert` | `upsert` | `update` | `destructive`), `table`
(schema-qualified, for insert, upsert and update), and `why` (a short plain sentence for the card when destructive).

Rules, in order; the first failure makes the call **destructive**:

1. Text present, at most 50,000 characters, parses, and is **exactly one statement**.
2. **Read**: a `SelectStmt` with no `INTO`, no locking clause.
3. **Insert**: an `InsertStmt` into one table, optional `ON CONFLICT … DO NOTHING` and
   `RETURNING`. `ON CONFLICT … DO UPDATE` is an **upsert**: it overwrites the row its conflict key
   names, so it needs both the insert and the update rule for that table (see Matching).
4. **Update**: an `UpdateStmt` on one table, no `FROM` join, whose `WHERE` **pins rows**: at the top
   level an `AND` chain with at least one `column = constant` or `column IN (constants)`. So
   `WHERE id = 42` and `WHERE email = 'a@b.c' AND status = 'open'` qualify; `WHERE true`,
   `WHERE 1=1`, `WHERE id > 0` and `WHERE a = 1 OR true` don't.
5. In every case, the whole tree (CTEs, subqueries, values, `RETURNING`) must:
   - contain only read `SELECT`s besides the top statement (a `DELETE` inside `WITH` → destructive);
   - call only functions on today's pure-function allowlist (unqualified names; `set_config`,
     `dblink`, `lo_*`, `pg_read_file` and user functions are not on it);
   - name no table or schema on the denied list (`auth`, `vault`, `pgsodium`, `pg_authid`,
     `pg_shadow`, `pg_user_mappings`, `pg_stat_activity`, `storage`);
   - target a table only in `public` or another non-system schema (unqualified means `public`).
6. Everything else is destructive: `DELETE`, `TRUNCATE`, `DROP`, `ALTER`, `CREATE`, `GRANT`/`REVOKE`,
   `DO`, `CALL`, `COPY`, `SET`/`RESET`, `BEGIN`/`COMMIT`/`ROLLBACK`, `EXPLAIN ANALYZE`, `LOCK`, any
   other statement type, more than one statement, or any parse or checker error (fail closed).

`call_risk` maps it: read → **read**, insert/upsert/update → **write**, destructive → **delete**.
`read_only_sql` stays as a first check: a query it accepts must also be a parsed read, so the
parser only ever narrows what runs. A test corpus covers the known bypasses: `COMMIT; DROP …`,
`WITH x AS (DELETE …) INSERT …`, `INSERT … SELECT set_config(…)`, dollar quoting, block and nested
comments, Unicode escapes, `SELECT … FOR UPDATE`, `SELECT … INTO`, `UPDATE … WHERE true`,
`UPDATE … WHERE 1=1`, schema-qualified and quoted names for denied tables.

If pgparse's API or wheels don't work out in the plan's first task, fall back to sqlglot with the
same rules and `read_only_sql` kept as a hard pre-filter (rejecting `$`, block comments, non-ASCII);
the plan stops and asks the owner before switching.

### 2. Rules ("always allow") get a scope

`standing_permissions` gets a surrogate `id` and two columns:

- `scope_kind`: `any` (today's meaning), `sql`, or `recipients`.
- `scope`: JSON. `sql`: `{"project": "<ref>", "statement": "insert"|"update", "table": "public.leads"}`
  (the project is the action's `ref` arg; a rule never reaches another project).
  `recipients`: `{"exact": "alice@acme.com"}` or `{"domain": "acme.com"}` or
  `{"channel": "C0123"}`.

Unique on (owner, agent, app, action, scope_kind, scope). Existing rows become `any`.

Which scopes an action can have comes from `config/app_risk.yaml`:

- `sql_actions:` (exists): actions with SQL get **only** `sql` rules. A migration deletes any `any`
  row on a listed SQL action (none should exist, since they were delete).
- `recipients:` (new): per send action, the args that hold recipients and their kind, e.g.
  `GMAIL_SEND_EMAIL: {email: [recipient_email, cc, bcc, extra_recipients]}`,
  `GMAIL_REPLY_TO_THREAD: {email: [recipient_email, cc, bcc, extra_recipients]}`,
  `SLACK_SEND_MESSAGE: {channel: [channel]}`, `SLACK_CHAT_POST_MESSAGE: {channel: [channel]}`,
  `GOOGLECALENDAR_CREATE_EVENT: {email: [attendees]}`, `GOOGLECALENDAR_UPDATE_EVENT: {email: [attendees]}`.
  Arg names are checked against the live Composio schemas in the plan. Such actions get **only**
  `recipients` rules for new grants.
- `resolve_recipients:` (new): a send whose recipients live elsewhere, with the read action that
  finds them: `GMAIL_SEND_DRAFT` → read the draft (`GMAIL_GET_DRAFT` or the listed equivalent) and
  take its To, Cc and Bcc. The gate runs that read first, then matches like a mapped send. If the
  read fails or finds no recipient, the call asks. (The draft could change between the read and the
  send; a small window, accepted, and the daily limit still applies.)
- `unscoped_sends:` (new): sends whose recipients can't be found from args or a lookup, e.g.
  `GOOGLECALENDAR_QUICK_ADD` (attendees inside free text). **No new always-allow** for these; the card
  shows "This can't be always allowed, because Zerolag can't tell who it reaches". Existing `any`
  rules on them keep working, labelled "to anyone".
- Every other write keeps `any` rules, as today. A send not in any list is treated as unscoped.
- **Steering.** `app_actions` marks each action that can't be always allowed and names the
  narrowable action of the same app when config gives one (`prefer:` in `app_risk.yaml`, e.g.
  quick add → create event), so employees pick the version that doesn't need the owner.

**Matching.** A call runs without asking when some rule of this employee for this app and action
matches:

- `any`: always.
- `sql`: the call's `ref` equals `project`, its table equals `table`, and its kind equals
  `statement`; an upsert needs both an `insert` and an `update` rule. Destructive never matches.
- `recipients`: **every** recipient in the call (all mapped args; strings, lists or comma-separated
  values, lower-cased, display names stripped) matches some rule: equal to `exact`, or the address's
  domain equals `domain`, or the channel equals `channel`. No recipient found → no match.

**Granting.** The card sends `always_allow: [{item_id, choice}]`; the server builds the scope from the
**stored item** (after any owner edit) and the choice, never from client-sent values:

- SQL: one choice, "inserts into `leads`" / "updates to rows in `leads`" (an upsert grants both),
  each naming the project when the owner has more than one. The server re-classifies the
  item's final query; destructive → refused with a plain sentence.
- Sends with a mapping: one choice per recipient set: "only these recipients" (one `exact` or
  `channel` rule each) or, when every address shares one company domain, "anyone at acme.com". Free
  mail domains (gmail.com, outlook.com, yahoo.com, icloud.com, proton.me and the like, a list in
  config) never get the domain choice.
- Other writes and sends: `any`, as today.

### 3. Always-ask floor

These never run without a card, whatever the rules, in both `app_run` and `app_propose`:

- risk **delete** or **pay** (including every destructive SQL call);
- browser steps and knowledge saves from outside (as today);
- Delegate over a personal token, collaborators' tests, dev tokens (as today);
- a call past the employee's daily limit (below);
- an action unknown to the provider's listing (as today, refused).

The card for a destructive SQL call shows its `why` ("Deletes rows", "Changes the table's
structure", "Updates rows without naming which ones", "Zerolag couldn't fully check this query") and
no always-allow box.

### 4. Daily limit per employee

- `app_calls` gets a nullable `rule_id`. An action that ran under a rule records it with outcome
  `auto_approved`.
- The limit applies to **every** rule, old `any` rules included.
- Before running under a rule, the gate counts this employee's `auto_approved` calls in the last 24
  hours. At or over the limit, the call becomes a card whose note says "Daily limit of N automatic
  actions reached".
- The limit is a column on every agent that can hold rules (employees, chat and io agents, and
  Delegate in Studio), default **200**, 0 to 2,000. It is set on the agent's Approvals page next to
  Always allowed; Delegate's next to its rules on the global Always allowed page.
- Reads don't count.

### 5. One gate for single calls and batches

A new `connections/gate.py` holds `decide(db, token, app, action, base_risk, args) -> Decision`
(`run` with optional `rule_id`, or `ask` with a note). `app_run` and `app_propose` both use it.
In a batch, reads run at once as today. A rule-matched write or send runs at once only when no
call before it in the batch is waiting for the owner; from the first waiting call on, every
non-read call goes into the one approval, so nothing runs out of order or ahead of a call the owner
may reject. All within the existing rate limit. A batch's per-call risk comes from
`call_risk`, fixing today's SELECT-in-a-batch card.

### 6. Studio

- **Approval card**: the checkbox becomes the rule sentence ("Always allow inserts into `leads` for
  this employee"); sends with a mapping offer the two recipient choices as radio options; a
  destructive SQL item shows its reason instead.
- **Always allowed** (employee page and the global list): each rule as its sentence, with how many
  times it ran in the last 7 days (from `app_calls.rule_id`) and a Remove button. Old `any` rules on
  mapped send actions read "Send email to anyone" with a hint "Remove and re-allow to narrow it".
- Revoke moves to `DELETE /api/agents/{agent_id}/permissions/{rule_id}`; the old path stays for
  `any` rules until Studio no longer calls it.

### 7. What changes for owners

- SQL reads in batches stop asking. Pinpointed updates and inserts can be always allowed per table.
- Destructive SQL keeps asking, now with a reason.
- Existing always-allow rules keep working unchanged (`any`); new send rules are narrow.

## Builder's calls (mine, marked for the owner to check)

- **Parser**: pgparse (BSD-3); sqlglot only after asking.
- **Update rule**: "pins rows" means a top-level `AND` chain with at least one `column = constant` or
  `column IN (constants)`.
- **Existing send rules stay `any`**, labelled "to anyone", rather than being removed; owners narrow
  them by removing and re-allowing. (Owner agreed 2026-12-18.)
- **The daily limit covers old `any` rules too.** (Owner agreed 2026-12-18.)
- **Unscoped sends get no new always-allow; draft sends resolve recipients by reading the draft;
  `app_actions` steers to narrowable actions.** (Owner agreed 2026-12-18.)
- **Daily limit default 200**, counted over a rolling 24 hours per employee.
- **Upserts** need both the insert and the update rule for the table.
- **SQL rules are tied to one Supabase project** (`ref`).
- **Batches**: an allowed write runs at once only if nothing before it in the batch waits.
- **The limit covers every agent with rules**, Delegate in Studio included.
- **`storage` schema** joins the denied names (Supabase keeps file metadata there).
- **Free-mail list** in `config/app_risk.yaml`.
- Card wording and layout within the existing card.

## Left to the plan

- Confirm pgparse's API (JSON parse tree) and that its wheel installs in the API image.
- Confirm Composio's recipient arg names for each mapped action, and the draft-read action and its
  result shape, from the live schemas.
- Migration order and the revoke path change in Studio.
- Updating `docs/guide.md` and the approvals section of the user docs.

## Testing

- `sql_risk`: the bypass corpus above, plus a corpus of real reporting queries that must stay reads.
- Rule matching: SQL kind/table, every-recipient matching, domain vs exact, free-mail refusal.
- Gate: floor cases never run; limit reached turns into a card; `app_propose` runs reads and
  rule-matched calls and asks for the rest.
- Granting: scope built from the stored item; edited-to-destructive refused; client-sent scope
  ignored.
- Migration: existing rows become `any`; any `any` row on a SQL action removed.
- Studio: card sentences and choices; Always allowed list with counts and removal.
