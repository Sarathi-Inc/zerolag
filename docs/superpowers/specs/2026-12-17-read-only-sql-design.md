# Read-only SQL runs without approval — design (small change)

Approved 2026-12-17.

## Why

An AI employee that answers questions from Supabase (seen on the hosted Zerolag, 17 Dec) asks
for approval on every query, even a plain `SELECT`. Supabase offers one SQL action,
`SUPABASE_BETA_RUN_SQL_QUERY` (args `ref`, `query`), and Composio tags it `destructiveHint`, so
Zerolag classes it as **delete**. A Q&A employee becomes a stream of approval cards; the only
escape, "always allow", would also let real writes through unasked.

## Goal

A call to a known SQL action whose `query` is clearly read-only is treated as a **read**: it
runs at once, like any other read. Everything else keeps today's risk and waits for approval.

## Non-goals

- Connected apps for chat/io agents (discussed, not now).
- Changing an action's listed risk (`app_actions` still shows the action's own level).
- Running the query inside a read-only transaction (Zerolag doesn't run the SQL; Composio does).

## Anti-goals

- A write ever classed as a read. When in doubt, it's not a read.

## Approaches

1. **Per call, from the query text, conservative (chosen).** A small lexer (quotes, comments)
   and an allowlist: one statement, starting `SELECT` or `WITH`; no write or session keywords;
   no `SELECT … INTO`, no locking clause; function calls only from an allowlist of common
   pure functions (a `SELECT` can call a function that writes). False "not read" costs only an
   approval card.
2. **A full SQL parser (sqlglot).** More precise, but a new dependency, and parsing alone still
   can't tell a pure function from one that writes; the allowlist is needed anyway.
3. **"Always allow" for the action.** Exists today; lets writes through. Rejected.

## Design

- `config/app_risk.yaml` gains `sql_actions:` mapping an action name to the arg holding the SQL
  (`SUPABASE_BETA_RUN_SQL_QUERY: query`). Other apps' SQL actions can be added there later.
- `zerolag/connections/sql_risk.py`: `read_only_sql(text) -> bool`.
- `risk.py`: `call_risk(app, action, risk, args)`: for a listed SQL action whose query is
  read-only, `read`; otherwise the action's own risk.
- `connections/tools.py` `app_run`: after the gate, the risk comes from `call_risk`. Audit,
  approval and "always allow" all see that per-call risk. A collaborator's test still waits
  for the owner, as today.

## Builder's calls

- The function allowlist (aggregates, string, date, math, JSON builders, window functions)
  and keyword lists; dollar-quoted strings and schema-qualified calls count as not read.
