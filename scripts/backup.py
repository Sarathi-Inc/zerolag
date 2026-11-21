"""Back up and restore the local stack (docs/operations/backup-and-restore.md, #39).

A logical, consistent copy of everything the platform keeps:

* the platform database and Temporal's two databases, as custom-format `pg_dump`s,
  taken inside their own containers so the tools match the servers;
* the cluster's roles (`pg_dumpall --roles-only`): the platform's grants and row-level
  security policies name them;
* every object in the payload bucket;
* a manifest: each file's SHA-256 and size, and each platform table's exact row count.

    uv run python scripts/backup.py backup  ./backups/2026-11-21
    uv run python scripts/backup.py restore ./backups/2026-11-21 --platform-db platform_restored
    uv run python scripts/backup.py verify  ./backups/2026-11-21 --platform-db platform_restored

Production uses point-in-time recovery (pgBackRest, ADR 0006) for the databases. This
is the local stack's procedure, and the drill (`scripts/test_backup.py`) that proves a
restore brings the platform back, with deletions since the backup applied again.
OpenBao is not here: the local stack runs it in memory (dev mode); production takes its
raft snapshots (`bao operator raft snapshot save`).
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ["docker", "compose", "-f", str(ROOT / "deploy" / "compose" / "docker-compose.yaml")]
PLATFORM = {"service": "platform-postgres", "user": "platform"}
TEMPORAL = {"service": "temporal-postgres", "user": "temporal"}
TEMPORAL_DATABASES = ("temporal", "temporal_visibility")


class BackupError(Exception):
    pass


# --- inside the database containers --------------------------------------------------------


def _exec(server: dict[str, str], *command: str, stdin: bytes | None = None) -> bytes:
    """A command in the server's container: its own pg_dump and pg_restore."""
    result = subprocess.run(  # noqa: S603 - fixed commands; names checked below
        [*COMPOSE, "exec", "-T", server["service"], *command],
        input=stdin,
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        raise BackupError(f"{command[0]} failed: {result.stderr.decode()[-500:]}")
    return result.stdout


def _name(database: str) -> str:
    if not database.replace("_", "").isalnum():
        raise BackupError(f"not a database name: {database!r}")
    return database


def _sql(server: dict[str, str], database: str, sql: str) -> list[str]:
    out = _exec(server, "psql", "-U", server["user"], "-d", _name(database), "-Atc", sql)
    return [line for line in out.decode().splitlines() if line]


def row_counts(database: str) -> dict[str, int]:
    """Every platform table's exact row count, as the owner (row-level security aside)."""
    tables = _sql(
        PLATFORM,
        database,
        "SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename",
    )
    if not tables:
        return {}
    union = " UNION ALL ".join(
        f"SELECT '{t}', count(*) FROM public.\"{t}\""  # noqa: S608 - catalog names, checked
        for t in tables
        if t.replace("_", "").isalnum()
    )
    return {
        name: int(n) for name, n in (line.split("|") for line in _sql(PLATFORM, database, union))
    }


# --- the object store ----------------------------------------------------------------------


def _store(bucket: str | None = None) -> Any:
    sys.path.insert(0, str(ROOT / "packages" / "worker" / "src"))
    from agent_worker.payloads import S3ObjectStore

    return S3ObjectStore(
        bucket or os.environ.get("PAYLOAD_BUCKET", "agent-payloads"),
        endpoint_url=os.environ.get("S3_ENDPOINT", "http://127.0.0.1:8333"),
        access_key=os.environ.get("S3_ACCESS_KEY", "local-access-key"),
        secret_key=os.environ.get("S3_SECRET_KEY", "local-secret-key-only"),
    )


def _object_path(out: Path, key: str) -> Path:
    path = (out / "objects" / key).resolve()
    if not str(path).startswith(str((out / "objects").resolve())):
        raise BackupError(f"an object key outside the backup: {key!r}")
    return path


# --- backup, restore, verify ---------------------------------------------------------------


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def backup(
    out: Path,
    *,
    platform_db: str = "platform",
    temporal: bool = True,
    store: Any = None,
    prefixes: tuple[str, ...] = ("",),
) -> dict[str, Any]:
    out.mkdir(parents=True, exist_ok=False)
    taken = dt.datetime.now(dt.UTC).isoformat()
    (out / "roles.sql").write_bytes(
        _exec(PLATFORM, "pg_dumpall", "-U", PLATFORM["user"], "--roles-only")
    )
    # One consistent snapshot per database: pg_dump runs in a single transaction.
    (out / "platform.dump").write_bytes(
        _exec(
            PLATFORM,
            "pg_dump",
            "-U",
            PLATFORM["user"],
            "-Fc",
            # Everything (the extensions schema holds pgvector's types) but tests' schemas.
            "--exclude-schema=test_*",
            _name(platform_db),
        )
    )
    counts = row_counts(platform_db)
    if temporal:
        for database in TEMPORAL_DATABASES:
            (out / f"{database}.dump").write_bytes(
                _exec(TEMPORAL, "pg_dump", "-U", TEMPORAL["user"], "-Fc", database)
            )
    store = store or _store()
    keys = sorted({key for prefix in prefixes for key in store.list_prefix(prefix)})
    for key in keys:
        path = _object_path(out, key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(store.get(key))
    files = {
        str(p.relative_to(out)): {"sha256": _sha256(p), "bytes": p.stat().st_size}
        for p in sorted(out.rglob("*"))
        if p.is_file()
    }
    manifest = {
        "taken_at": taken,
        "platform_db": platform_db,
        "temporal": temporal,
        "object_prefixes": list(prefixes),
        "objects": len(keys),
        "row_counts": counts,
        "files": files,
    }
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True))
    return manifest


def check_files(backup_dir: Path) -> dict[str, Any]:
    """The manifest, once every file it lists is there and unchanged."""
    manifest = json.loads((backup_dir / "manifest.json").read_text())
    for name, expected in manifest["files"].items():
        path = backup_dir / name
        if not path.is_file() or _sha256(path) != expected["sha256"]:
            raise BackupError(f"{name} is missing or changed since the backup was taken")
    return manifest


def restore(
    backup_dir: Path,
    *,
    platform_db: str,
    temporal_suffix: str = "",
    objects: bool = True,
    store: Any = None,
) -> dict[str, Any]:
    """Into fresh databases (`platform_db`, and Temporal's with `temporal_suffix`): they
    must not exist yet. Restoring over the live ones is the runbook's, with the stack
    stopped."""
    manifest = check_files(backup_dir)
    # Roles first: the dump's grants and policies name them. Existing ones are kept.
    roles = (backup_dir / "roles.sql").read_bytes()
    _exec(
        PLATFORM, "psql", "-U", PLATFORM["user"], "-d", "postgres", "-q", stdin=_existing_ok(roles)
    )
    _exec(PLATFORM, "createdb", "-U", PLATFORM["user"], _name(platform_db))
    _exec(
        PLATFORM,
        "pg_restore",
        "-U",
        PLATFORM["user"],
        "-d",
        _name(platform_db),
        "--exit-on-error",
        "--clean",
        "--if-exists",  # a new database has its own empty `public` schema
        stdin=(backup_dir / "platform.dump").read_bytes(),
    )
    if manifest["temporal"]:
        for database in TEMPORAL_DATABASES:
            target = _name(database + temporal_suffix)
            _exec(TEMPORAL, "createdb", "-U", TEMPORAL["user"], target)
            _exec(
                TEMPORAL,
                "pg_restore",
                "-U",
                TEMPORAL["user"],
                "-d",
                target,
                "--exit-on-error",
                "--no-owner",
                stdin=(backup_dir / f"{database}.dump").read_bytes(),
            )
    if objects:
        store = store or _store()
        base = backup_dir / "objects"
        for path in sorted(base.rglob("*")) if base.exists() else []:
            if path.is_file():
                store.put(str(path.relative_to(base)), path.read_bytes())
    return manifest


def _existing_ok(roles: bytes) -> bytes:
    """`pg_dumpall --roles-only` re-creates every role; on a server that has them, each
    CREATE fails. Each becomes a block that skips a role that exists; the rest is kept."""
    skip = "EXCEPTION WHEN duplicate_object THEN NULL; END $$;"
    lines = [
        f"DO $$ BEGIN {line.rstrip(';')}; {skip}" if line.startswith("CREATE ROLE ") else line
        for line in roles.decode().splitlines()
    ]
    return "\n".join(lines).encode()


def verify(backup_dir: Path, *, platform_db: str) -> dict[str, tuple[int, int]]:
    """Each table whose restored row count differs from the backup's: empty when all match."""
    manifest = check_files(backup_dir)
    restored = row_counts(platform_db)
    expected = manifest["row_counts"]
    return {
        table: (expected.get(table, 0), restored.get(table, 0))
        for table in sorted(set(expected) | set(restored))
        if expected.get(table, 0) != restored.get(table, 0)
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="backup.py", description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    b = sub.add_parser("backup", help="take a backup into a new directory")
    b.add_argument("out", type=Path)
    b.add_argument("--platform-db", default="platform")
    b.add_argument("--no-temporal", action="store_true")
    r = sub.add_parser("restore", help="restore into fresh databases")
    r.add_argument("backup", type=Path)
    r.add_argument("--platform-db", required=True, help="a new database's name")
    r.add_argument("--temporal-suffix", required=True, help="e.g. _restored")
    r.add_argument("--no-objects", action="store_true")
    v = sub.add_parser("verify", help="compare a restored database with the backup")
    v.add_argument("backup", type=Path)
    v.add_argument("--platform-db", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "backup":
            m = backup(args.out, platform_db=args.platform_db, temporal=not args.no_temporal)
            rows, tables = sum(m["row_counts"].values()), len(m["row_counts"])
            print(f"backed up {rows} rows in {tables} tables and {m['objects']} objects")
        elif args.command == "restore":
            restore(
                args.backup,
                platform_db=args.platform_db,
                temporal_suffix=args.temporal_suffix,
                objects=not args.no_objects,
            )
            print(f"restored into {args.platform_db}; now verify, then reapply deletions")
        else:
            differ = verify(args.backup, platform_db=args.platform_db)
            for table, (was, now) in differ.items():
                print(f"  {table}: {was} rows in the backup, {now} restored")
            print("restored database matches the backup" if not differ else "MISMATCH")
            return 1 if differ else 0
    except BackupError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
