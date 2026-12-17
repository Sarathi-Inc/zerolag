# Read-only SQL without approval — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A call to a listed SQL action whose query is clearly read-only runs as a read (no approval); everything else keeps its risk.

**Architecture:** A conservative lexer-based check (`read_only_sql`) and a per-call risk (`call_risk`) applied in `app_run` right after the gate, before standing permissions, approvals and audit.

**Tech Stack:** Python 3.12, FastAPI, pytest (async), no new dependencies.

**Spec:** `docs/superpowers/specs/2026-12-17-read-only-sql-design.md`

## Global Constraints

- No new dependencies.
- When in doubt, not a read.
- Errors shown to people stay plain sentences (no change expected).

## Review Focus

- A `SELECT` calling a function that writes (`SELECT delete_all()`, `SELECT public.fn()`) → not read.
- Two statements (`SELECT 1; DELETE FROM t`) and a write hidden after a comment or inside a CTE (`WITH x AS (DELETE … RETURNING *) SELECT …`) → not read.
- Keywords inside string literals (`WHERE note = 'please delete'`) → still read.
- `SELECT … INTO new_table`, `FOR UPDATE` / `FOR SHARE` → not read.
- Missing, empty or non-string `query` arg → not read (keeps the action's risk).

---

### Task 1: `read_only_sql`

**Files:**
- Create: `services/zerolag/zerolag/connections/sql_risk.py`
- Test: `services/zerolag/tests/test_sql_risk.py`

**Interfaces:**
- Produces: `read_only_sql(text: object) -> bool`

- [ ] **Step 1: Write the failing tests** — parametrized `test_reads` (True) and `test_not_reads` (False):
  - reads: `"select * from orders"`, `"SELECT id, sum(total) FROM orders WHERE note = 'please delete' GROUP BY id;"`, `"with t as (select 1 as a) select count(*) from t"`, `"-- top\nselect lower(name) from c /* x */ limit 5"`, `"select * from a join b on (a.id = b.id) where a.x in (1,2) and exists (select 1 from c)"`, `"select row_number() over (partition by a order by b) from t"`, `"select coalesce(x, 0)::numeric from t"`.
  - not reads: `""`, `None`, `42`, `"delete from t"`, `"select 1; delete from t"`, `"select 1;;"`, `"with x as (delete from t returning *) select * from x"`, `"select * into t2 from t"`, `"select * from t for update"`, `"select * from t for share"`, `"select delete_everything()"`, `"select public.fn()"`, `"select pg_terminate_backend(1)"`, `"select $$x$$"`, `"select 'unterminated"`, `"explain analyze delete from t"`, `"set role admin"`, `"select nextval('s')"`, `"copy t to stdout"`.
- [ ] **Step 2:** `cd services/zerolag && uv run pytest tests/test_sql_risk.py -q` → FAIL (module missing).
- [ ] **Step 3: Implement** — strip `--`/`/* */` comments and `'…'`/`"…"` quoted text (unterminated → False; `$` anywhere outside strings → False); drop one trailing `;`, any other `;` → False; first word `select` or `with`; no word from WRITE_WORDS (insert update delete merge upsert create alter drop truncate grant revoke copy call do execute prepare lock vacuum analyze refresh cluster reindex comment security set reset notify listen discard into share returning); every `name(` call has `name` in an allowlist of SQL keywords that take parentheses and common pure functions, and is not preceded by `.`.
- [ ] **Step 4:** rerun → PASS.

### Task 2: per-call risk in `app_run`

**Files:**
- Modify: `config/app_risk.yaml` (add `sql_actions: {SUPABASE_BETA_RUN_SQL_QUERY: query}`)
- Modify: `services/zerolag/zerolag/connections/risk.py` (add `call_risk`)
- Modify: `services/zerolag/zerolag/connections/tools.py` (`app_run`: `risk = call_risk(app_slug, action, gated.risk, args)`)
- Test: `services/zerolag/tests/test_connections_risk.py`, `services/zerolag/tests/test_connections_tools.py`

**Interfaces:**
- Consumes: `read_only_sql`
- Produces: `call_risk(app: str, action: str, risk: Risk, args: dict, overrides_path: Path | None = None) -> Risk`

- [ ] **Step 1: Failing tests**
  - `test_call_risk_read_only_sql_is_read`: `call_risk("supabase", "SUPABASE_BETA_RUN_SQL_QUERY", "delete", {"query": "select 1"}) == "read"`; with `"delete from t"` → `"delete"`; with `{}` → `"delete"`; other action with a select query → its own risk.
  - `test_read_only_sql_runs_without_approval` (tools): fake supabase app with `ActionInfo("SUPABASE_BETA_RUN_SQL_QUERY", "Run SQL", risk_hint="destructiveHint")`; `select count(*) from orders` runs (fake.calls has it, audit risk `"read"`); `delete from orders` → `approval_required`, audit risk `"delete"`.
- [ ] **Step 2:** run → FAIL.
- [ ] **Step 3: Implement** `call_risk` (loads `sql_actions` from the same YAML, cached) and the one-line change in `app_run`.
- [ ] **Step 4:** `uv run pytest tests/test_connections_risk.py tests/test_connections_tools.py tests/test_sql_risk.py -q` → PASS; then `scripts/check py`.
- [ ] **Step 5: Commit** `fix(connections): read-only SQL queries run without approval`.
