# 0007. Tenant isolation in PostgreSQL

- Status: accepted
- Date: 2026-11-16 (proposed), 2026-11-16 (accepted)
- Issue: [#72](https://github.com/Sarathi-Inc/agent-builder/issues/72)

## Context

Agent Builder is multi-tenant (§2). The [technical guide, §12](../architecture/technical-guide-v2.1.md#tenant-isolation) sets these rules:

- Every durable record carries a tenant ID.
- PostgreSQL Row-Level Security (RLS) is on for tenant-owned tables, *and* application services also enforce authorisation: **RLS is defence in depth, not the only check.**
- Tenant and principal values come from signed platform context, **never from model output or caller-controlled fields.**
- Cross-tenant access tests are part of the release gate (acceptance #21).

RLS is easy to get subtly wrong. This ADR fixes the roles, how the tenant reaches the database, the policy shape, and the migrations tool, so every phase-3 table follows one pattern.

## Decision

### 1. Roles

| Role | Login | Owns objects | RLS applies | Used by |
| --- | --- | --- | --- | --- |
| `agent_builder_owner` | Only for migrations | Yes, all tables and functions | **Yes** (`FORCE ROW LEVEL SECURITY`) | The migration runner |
| `agent_builder_app` | Yes | No | Yes | Every platform service and worker |
| `agent_builder_readonly` | Yes | No | Yes | Support tooling and dashboards |

- **No application role has `BYPASSRLS`, and none is a superuser.** The database superuser is for break-glass operations only, outside the application, and audited.
- `agent_builder_app` gets `SELECT`, `INSERT`, `UPDATE` and `DELETE` on tables, and nothing else: no `TRUNCATE`, no DDL, no `REFERENCES` grants.
- **Table owners normally bypass RLS.** Every tenant-owned table therefore uses `FORCE ROW LEVEL SECURITY`, so even the owner, and so even a migration's data step, sees only the tenant it set.

### 2. How the tenant reaches the database

- Trusted platform code, and only that code, sets the tenant **per transaction**:

  ```sql
  BEGIN;
  SELECT set_config('app.tenant_id', $1, true);   -- true = local to this transaction
  ...
  COMMIT;
  ```

  The value comes from the run's trusted context (`TemporalEngine.start` today; the gateway's verified identity from phase 6). It never comes from spec input, connector data or model output.
- **Transaction-local only.** A session-level `SET` would leak between requests on pooled connections. Local settings end at `COMMIT` or `ROLLBACK`, so they're safe with transaction-mode connection poolers.
- The data-access layer exposes one way to run tenant work: `async with db.tenant(tenant_id) as conn:`, which opens the transaction and sets the tenant. Raw connections aren't handed out.

### 3. Policy shape

One function reads the setting. **A cleared setting reads as the empty string**, not NULL, so it goes through `NULLIF` (an empty or missing tenant then matches nothing):

```sql
CREATE FUNCTION app_tenant() RETURNS uuid
  LANGUAGE sql STABLE
  AS $$ SELECT NULLIF(current_setting('app.tenant_id', true), '')::uuid $$;
```

Every tenant-owned table:

```sql
ALTER TABLE <t> ENABLE ROW LEVEL SECURITY;
ALTER TABLE <t> FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON <t>
  USING (tenant_id = app_tenant())          -- rows you can see, update and delete
  WITH CHECK (tenant_id = app_tenant());    -- rows you can insert or update into
```

- `tenant_id uuid NOT NULL` on every tenant-owned table, and as the leading column of its indexes.
- Without a tenant set, queries return nothing and writes fail. They never return everything.
- **Global tables** (for example, the connector catalog and rate cards) have no `tenant_id` and are listed explicitly in the migrations, so a forgotten policy can't hide among them.

### 4. Enforcement in CI

- **A schema test** fails if any table with a `tenant_id` column lacks `relrowsecurity` *and* `relforcerowsecurity`, or lacks a `tenant_isolation` policy, or if any table is neither tenant-owned nor on the global list.
- **Cross-tenant tests** (acceptance #21): as tenant A, through `agent_builder_app`, tenant B's rows can't be selected, inserted, updated or deleted. That holds even with hand-written SQL, with no tenant set, and with an empty one.
- **Application checks stay.** Services still authorise every request (§12). These tests prove RLS holds *if* an application check is ever missed.

### 5. Migrations

- **Versioned SQL files** (`packages/platform-db/src/platform_db/migrations/NNNN_name.sql`, inside the package so they ship with it), applied in order by a small in-repo runner using `asyncpg`, which is already a dependency. Each file runs in one transaction. The runner records it in `schema_migrations` with a checksum, and refuses to start if an applied file has since been edited.
- **Plain SQL rather than an ORM tool,** because the important parts (policies, grants, functions) are SQL anyway, and reviewers should read exactly what runs.
- **Forward-only.** Breaking changes use expand → migrate → contract across releases (§16). A rollback never relies on undoing a migration.
- `connector_operations` (#56) moves from create-on-connect into the first migration and becomes tenant-owned (`tenant_id NOT NULL`). Its existing local and test data is disposable; nothing is in production.

### 6. Tenant context outside the database

- **Runs:** the execution envelope carries `tenant_id` and the principal from admission (#76). Activities receive them beside, never inside, the agent's data. The Temporal search attribute holds the tenant ID only (ADR 0005, rule 6).
- **Object storage:** payload and document keys get a tenant prefix (#68). The payload codec has no direct view of the run, so #68 picks the mechanism.
- **Temporal namespaces** stay per environment, not per tenant (ADR 0005). Isolation is enforced here, in the platform.

## Resolved review questions

1. **Migrations: the in-repo SQL runner.** Versioned SQL files, applied by a small `asyncpg` runner with checksums. No ORM migration tool.
2. **Tenant IDs: UUIDv7.** They're time-ordered, so `tenant_id`-leading indexes stay compact. Generated by the platform, never by callers.
3. **Cross-tenant operations: no bypass role.** Platform-wide work, such as billing totals in phase 7, goes through narrowly scoped `SECURITY DEFINER` functions, each reviewed in its own PR and audited when called.
   - *Note (#77):* because `FORCE ROW LEVEL SECURITY` binds the owner too, a `SECURITY DEFINER` function sees only the tenant set in the transaction. The first such function, `list_tenant_ids()`, therefore reads through an extra policy on `tenants` that only `agent_builder_owner` can use. It returns IDs only. Jobs then work inside each tenant's own transaction, so the data itself stays under RLS.

## Consequences

- Isolation holds at two independent layers, and CI proves the database layer by itself.
- Every query needs a transaction with the tenant set. That's slightly more ceremony, but it's centralised in `db.tenant(...)`.
- Indexes lead with `tenant_id`, which fits RLS's predicates and keeps per-tenant queries fast.
- A forgotten policy fails CI instead of silently exposing data.
- Platform-wide reporting must go through explicit, reviewed functions. There's no shortcut role.
