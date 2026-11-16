# platform-db

Versioned schema changes for the **platform database** (the PostgreSQL that holds tenants, memory, knowledge and the connector operation journal; Temporal has its own). See [ADR 0007](../../docs/adr/0007-tenant-isolation.md) §5 and [issue #74](https://github.com/Sarathi-Inc/agent-builder/issues/74).

## Use it

With the local stack running ([`deploy/compose`](../../deploy/compose/)):

```bash
uv run platform-db migrate            # apply pending migrations
uv run platform-db status             # applied and pending
uv run platform-db snapshot --check   # is schema.snapshot up to date?
uv run platform-db snapshot --write   # regenerate it after adding a migration
```

The database comes from `--dsn`, else `AGENT_BUILDER_DATABASE_URL`, else the local stack. In production, migrations run as the owner role (`agent_builder_owner`), as a deploy step before new code starts. Services and workers never create or change tables.

From Python:

```python
from platform_db import migrate

applied = await migrate(dsn)  # public
applied = await migrate(dsn, schema="test_x")  # an isolated schema (tests)
```

## How it works

- **Migrations are plain SQL** in [`src/platform_db/migrations/`](src/platform_db/migrations/), named `NNNN_name.sql` and numbered from `0001` with no gaps. Reviewers read exactly what runs: tables, grants, policies and functions alike.
- **Each file runs in one transaction,** together with its row in `schema_migrations` (version, name, SHA-256 checksum). A failing migration leaves nothing behind and isn't recorded.
- **Applied files are immutable.** If an applied file has since been edited, or the database has a migration this code doesn't know (it's older than the database), the runner refuses to run. Fix forward with a new migration.
- **One runner at a time.** A PostgreSQL advisory lock serialises runners, so two deploys starting at once apply each migration exactly once.
- **`schema.snapshot`** is a readable description of what the migrations produce on an empty database: tables and their row-level security flags, columns, constraints, indexes, policies and functions. CI rebuilds it and fails if it differs, so every schema change shows up in review as a diff of that file.

Statements that can't run inside a transaction (such as `CREATE INDEX CONCURRENTLY`) aren't supported yet. Large tables will need them, and the runner will grow an opt-out marker then.

## Adding a migration

1. Add the next file, for example `0002_tenants.sql`.
2. Run `uv run platform-db snapshot --write`, and commit the snapshot with the migration.
3. Tenant-owned tables follow ADR 0007: a `tenant_id` column, `ENABLE` **and** `FORCE ROW LEVEL SECURITY`, and the `tenant_isolation` policy.

## Breaking changes: expand → migrate → contract

The runner is **forward-only**. There are no down migrations, and a rollback of the code must never need one. During a deploy, old and new code run against the same schema, so a breaking change (renaming or retyping a column, splitting a table, adding `NOT NULL` to a populated column) is spread over several releases:

1. **Expand** (release N). Add the new shape alongside the old: a new column, table or index, nullable or with a default. Nothing that old code relies on changes.
2. **Migrate** (release N). New code writes both shapes and reads the new one, falling back to the old. Backfill existing rows in batches, from a job rather than a migration, so no long transaction holds locks.
3. **Verify.** Check that nothing reads or writes the old shape any more: logs, metrics, or a query that finds rows not yet backfilled.
4. **Contract** (release N+1 or later, once no instance of release N−1 can still be running). Drop the old column or table, and add the constraints (`NOT NULL`, foreign keys) that the backfill made safe.

Rolling back release N is then just running the old code: the old shape is still there. Rolling back after the contract is fixed forward.

## Tests

`uv run pytest packages/platform-db` needs a PostgreSQL in `AGENT_BUILDER_DATABASE_URL` (CI provides one; the tests skip without it). Each test migrates its own throwaway schema and drops it afterwards.
