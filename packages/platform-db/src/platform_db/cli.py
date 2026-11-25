"""`platform-db`: apply migrations, show their status, and check the schema snapshot.

    platform-db migrate              # apply pending migrations
    platform-db status               # applied and pending migrations
    platform-db wait [--timeout S]   # until the database is up and nothing is pending
    platform-db snapshot --check     # fail if schema.snapshot is out of date
    platform-db snapshot --write     # regenerate schema.snapshot
    platform-db expire-memories      # delete memories past their retention (schedule it)
    platform-db settle-overdue       # charge unreconciled unknown charges in full (schedule it)
    platform-db pending TENANT [--execution ID]           # unknown charges, and a run's exposure
    platform-db reconcile TENANT OPERATION --charged X --by NAME --reason TEXT
    platform-db create-tenant NAME                       # prints the new tenant's ID
    platform-db grant TENANT CREDITS                     # add credits to its account
    platform-db tenant-limits TENANT [--rpm X] [--max-active-runs N] [--plan NAME=VALUE ...]
                              [--conversation-retention-days N]
    platform-db tenant-pool TENANT (POOL | --shared)  # a dedicated worker pool, or shared
    platform-db map-identity TENANT ISSUER ORGANIZATION  # an identity provider's org -> tenant
    platform-db provider-limit PROVIDER [--concurrent N] [--rpm X]   # shared by every worker
    platform-db budget TENANT [--daily X] [--monthly X]              # a tenant's spending limits

The database comes from `--dsn`, else `AGENT_BUILDER_DATABASE_URL`, else the
local stack (`deploy/compose`). Migrations run as the owner role (ADR 0007).
"""

from __future__ import annotations

import argparse
import asyncio
import difflib
import os
import sys

from .runner import MigrationError, migrate, status
from .snapshot import SNAPSHOT, build

LOCAL_DSN = "postgresql://platform:platform-local-only@127.0.0.1:5432/platform"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="platform-db", description=__doc__.splitlines()[0])
    parser.add_argument("--dsn", default=os.environ.get("AGENT_BUILDER_DATABASE_URL", LOCAL_DSN))
    parser.add_argument("--schema", help="apply to this schema instead of public")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("migrate", help="apply pending migrations")
    commands.add_parser("status", help="list applied and pending migrations")
    wait = commands.add_parser(
        "wait", help="wait until the database is reachable and no migration is pending"
    )
    wait.add_argument("--timeout", type=float, default=600.0, help="seconds (default 600)")
    expire = commands.add_parser("expire-memories", help="delete expired memories")
    expire.add_argument("--role", help="SET ROLE to this platform role first (local use)")
    overdue = commands.add_parser(
        "settle-overdue", help="charge pending holds older than the settlement window"
    )
    overdue.add_argument("--hours", type=float, default=24.0)
    overdue.add_argument("--role", help="SET ROLE to this platform role first (local use)")
    pend = commands.add_parser("pending", help="a tenant's unknown charges, or a run's exposure")
    pend.add_argument("tenant")
    pend.add_argument("--execution", help="a run: its charges, holds and pending charges")
    pend.add_argument("--role", help="SET ROLE to this platform role first (local use)")
    rec = commands.add_parser("reconcile", help="settle one pending charge with its real cost")
    rec.add_argument("tenant")
    rec.add_argument("operation")
    rec.add_argument("--charged", required=True, help="credits it really cost (0: nothing)")
    rec.add_argument("--by", required=True, help="who decided")
    rec.add_argument("--reason", required=True)
    rec.add_argument("--role", help="SET ROLE to this platform role first (local use)")
    ct = commands.add_parser("create-tenant", help="create a tenant and print its ID")
    ct.add_argument("name")
    ct.add_argument("--role", help="SET ROLE to this platform role first (local use)")
    mi = commands.add_parser(
        "map-identity", help="map an identity provider's organisation to a tenant (ADR 0012)"
    )
    mi.add_argument("tenant")
    mi.add_argument("issuer", help="the provider's issuer URL, exactly as in its tokens")
    mi.add_argument("organization", help="the organisation's alias, as in the token's claim")
    mi.add_argument("--role", help="SET ROLE to this platform role first (local use)")
    plim = commands.add_parser("provider-limit", help="set a model provider's shared limits")
    plim.add_argument("provider")
    plim.add_argument("--concurrent", type=int, help="calls in flight at once")
    plim.add_argument("--rpm", type=float, help="requests per minute")
    tp = commands.add_parser(
        "tenant-pool",
        help="run a tenant's new runs on a dedicated worker pool, or on shared workers (#223)",
    )
    tp.add_argument("tenant")
    which = tp.add_mutually_exclusive_group(required=True)
    which.add_argument("pool", nargs="?", help="the pool's name: the chart's workers.pools key")
    which.add_argument("--shared", action="store_true", help="back to the shared workers")
    tl = commands.add_parser(
        "tenant-limits",
        help="set a tenant's requests a minute per caller, active runs, and plan (ADR 0012 §6)",
    )
    tl.add_argument("tenant")
    tl.add_argument("--rpm", type=float, help="requests a minute, for each of its callers")
    tl.add_argument("--max-active-runs", type=int, help="runs it may have active at once")
    tl.add_argument(
        "--conversation-retention-days",
        type=int,
        help="days its conversations are kept after their last message, 1 to 365 (ADR 0020); "
        "set alone, it changes only that",
    )
    tl.add_argument(
        "--plan",
        action="append",
        default=[],
        metavar="NAME=VALUE",
        help="a limit its runs get at most, e.g. max_cost_credits=5 (repeat for several)",
    )
    gr = commands.add_parser("grant", help="add credits to a tenant's account")
    gr.add_argument("tenant")
    gr.add_argument("credits")
    gr.add_argument("--reason", default="granted by an operator")
    gr.add_argument("--role", help="SET ROLE to this platform role first (local use)")
    bud = commands.add_parser("budget", help="set a tenant's daily and monthly spending limits")
    bud.add_argument("tenant")
    bud.add_argument("--daily", help="credits per UTC day")
    bud.add_argument("--monthly", help="credits per UTC month")
    bud.add_argument("--role", help="SET ROLE to this platform role first (local use)")
    snap = commands.add_parser("snapshot", help="compare or regenerate schema.snapshot")
    mode = snap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true", help="fail if the snapshot is stale")
    mode.add_argument("--write", action="store_true", help="regenerate the snapshot")
    args = parser.parse_args(argv)
    try:
        return asyncio.run(_run(args))
    except MigrationError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


async def _run(args: argparse.Namespace) -> int:
    if args.command == "migrate":
        done = await migrate(args.dsn, schema=args.schema)
        for migration in done:
            print(f"applied {migration.filename}")
        if not done:
            print("up to date")
        return 0
    if args.command == "wait":
        return await _wait(args.dsn, args.schema, args.timeout)
    if args.command == "status":
        done, pending = await status(args.dsn, schema=args.schema)
        for row in done:
            print(f"applied  {row.version:04d}_{row.name}  {row.applied_at:%Y-%m-%d %H:%M:%S}")
        for migration in pending:
            print(f"pending  {migration.filename}")
        return 0
    if args.command == "expire-memories":
        from .database import Database
        from .memory import MemoryStore

        db = await Database.connect(args.dsn, schema=args.schema, role=args.role, max_size=2)
        try:
            print(f"expired {await MemoryStore(db).expire()} memories")
        finally:
            await db.close()
        return 0
    if args.command in ("settle-overdue", "pending", "reconcile", "budget", "grant"):
        return await _ledger(args)
    if args.command == "tenant-pool":
        from .callers import CallerLimits
        from .database import Database

        db = await Database.connect(args.dsn, schema=args.schema, max_size=2)  # an operator
        try:
            await CallerLimits(db).set_pool(args.tenant, None if args.shared else args.pool)
        except ValueError as exc:
            print(exc, file=sys.stderr)
            return 2
        finally:
            await db.close()
        where = "shared workers" if args.shared else f"the {args.pool} pool"
        print(f"{args.tenant}: new runs go to {where}")
        return 0
    if args.command == "tenant-limits":
        from .callers import CallerLimits
        from .database import Database

        plan = {}
        for item in args.plan:
            name, _, value = item.partition("=")
            try:
                plan[name] = float(value)
            except ValueError:
                print(f"--plan {item}: expected NAME=NUMBER", file=sys.stderr)
                return 2
        db = await Database.connect(args.dsn, schema=args.schema, max_size=2)  # an operator
        days = args.conversation_retention_days
        try:
            if days is not None:
                await CallerLimits(db).set_conversation_retention(args.tenant, days)
            if days is None or args.rpm or args.max_active_runs or plan:
                await CallerLimits(db).set(
                    args.tenant,
                    requests_per_minute=args.rpm,
                    max_active_runs=args.max_active_runs,
                    plan=plan,
                )
        except ValueError as exc:
            print(exc, file=sys.stderr)
            return 2
        finally:
            await db.close()
        shown = ", ".join(f"{k}={v:g}" for k, v in plan.items()) or "none"
        rpm = f"{args.rpm:g}" if args.rpm else "default"
        print(
            f"{args.tenant}: {rpm} requests a minute per caller, "
            f"{args.max_active_runs or 'default'} active runs, plan: {shown}"
        )
        return 0
    if args.command in ("create-tenant", "map-identity"):
        from .database import Database

        db = await Database.connect(args.dsn, schema=args.schema, role=args.role, max_size=2)
        try:
            if args.command == "create-tenant":
                print(await db.create_tenant(args.name))
            else:
                async with db.tenant(args.tenant) as conn:
                    await conn.execute(
                        """INSERT INTO tenant_identities (tenant_id, issuer, organization)
                           VALUES (app_tenant(), $1, $2) ON CONFLICT DO NOTHING""",
                        args.issuer.rstrip("/"),
                        args.organization,
                    )
                print(f"{args.issuer} / {args.organization} -> {args.tenant}")
        finally:
            await db.close()
        return 0
    if args.command == "provider-limit":
        from .database import Database
        from .limits import ProviderLimits

        db = await Database.connect(args.dsn, schema=args.schema, max_size=2)  # as the owner
        try:
            await ProviderLimits(db).set(
                args.provider, max_concurrent=args.concurrent, requests_per_minute=args.rpm
            )
        finally:
            await db.close()
        print(f"{args.provider}: {args.concurrent or 'any'} at once, {args.rpm or 'any'} a minute")
        return 0
    current = await build(args.dsn)
    if args.write:
        SNAPSHOT.write_text(current, encoding="utf-8")
        print(f"wrote {SNAPSHOT}")
        return 0
    stored = SNAPSHOT.read_text(encoding="utf-8") if SNAPSHOT.exists() else ""
    if stored == current:
        print("schema.snapshot is up to date")
        return 0
    sys.stdout.writelines(
        difflib.unified_diff(
            stored.splitlines(keepends=True),
            current.splitlines(keepends=True),
            "schema.snapshot",
            "migrations",
        )
    )
    print("\nschema.snapshot is out of date: run `uv run platform-db snapshot --write`")
    return 1


async def _ledger(args: argparse.Namespace) -> int:
    from datetime import timedelta

    from .database import Database
    from .ledger import Ledger, LedgerError

    db = await Database.connect(args.dsn, schema=args.schema, role=args.role, max_size=2)
    ledger = Ledger(db)
    try:
        if args.command == "settle-overdue":
            done = await ledger.settle_overdue_everywhere(older_than=timedelta(hours=args.hours))
            for tenant, operations in done.items():
                for operation in operations:
                    print(f"charged in full  {tenant}  {operation}")
            print(f"settled {sum(len(v) for v in done.values())} overdue charges")
        elif args.command == "grant":
            await ledger.grant(args.tenant, args.credits, reason=args.reason)
            balance = await ledger.balance(args.tenant)
            print(f"{args.tenant}: +{args.credits} credits, {balance.available} available")
        elif args.command == "budget":
            await ledger.set_budget(args.tenant, daily=args.daily, monthly=args.monthly)
            print(
                f"{args.tenant}: {args.daily or 'no'} daily, {args.monthly or 'no'} monthly limit"
            )
        elif args.command == "pending":
            if args.execution:
                e = await ledger.exposure(args.tenant, args.execution)
                print(
                    f"charged {e.charged}  held {e.held}  pending {e.pending}  at most {e.at_most}"
                )
            for row in await ledger.pending(args.tenant, execution_id=args.execution):
                print(
                    f"{row['operation_id']}  {row['credits']} credits  "
                    f"pending since {row['pending_since']:%Y-%m-%d %H:%M:%S}"
                )
        else:
            try:
                r = await ledger.reconcile(
                    args.tenant,
                    args.operation,
                    charged=args.charged,
                    by=args.by,
                    reason=args.reason,
                )
            except LedgerError as exc:
                print(f"error: {exc}", file=sys.stderr)
                return 1
            print(f"{r.operation_id} is {r.status}")
    finally:
        await db.close()
    return 0


async def _wait(dsn: str, schema: str | None, timeout: float, interval: float = 3.0) -> int:
    """For a pod's init container (ADR 0017, #222): the app starts only once the
    migrations Job has applied everything this image expects. A migration that fails
    (or checksums that disagree) is an error, not something to wait out."""
    import time

    deadline = time.monotonic() + timeout
    said = None
    while True:
        try:
            _, pending = await status(dsn, schema=schema)
            if not pending:
                print("migrations are up to date")
                return 0
            news = f"waiting for {len(pending)} pending migrations ({pending[0].filename}, ...)"
        except MigrationError as exc:
            print(f"the database's migrations disagree with this image: {exc}", file=sys.stderr)
            return 1
        except (OSError, ConnectionError) as exc:  # not up yet
            news = f"waiting for the database: {type(exc).__name__}"
        except Exception as exc:  # asyncpg's own errors, while it starts
            news = f"waiting for the database: {type(exc).__name__}"
        if news != said:
            print(news, flush=True)
            said = news
        if time.monotonic() >= deadline:
            print(f"gave up after {timeout:.0f} s: {news}", file=sys.stderr)
            return 1
        await asyncio.sleep(interval)
