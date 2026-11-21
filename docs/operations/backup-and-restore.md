# Backup and restore

How to back up the platform, how to restore it, and how a restore respects every deletion made since the backup was taken ([§12](../architecture/technical-guide-v2.1.md#backups-and-recovery), acceptance [#39](https://github.com/Sarathi-Inc/agent-builder/issues/39)).

## What's backed up

| Store | How | In the local stack |
| --- | --- | --- |
| The platform database | A consistent `pg_dump` (custom format), and the cluster's roles: the grants and row-level security policies name them | [`scripts/backup.py`](../../scripts/backup.py) |
| Temporal's databases (`temporal`, `temporal_visibility`) | The same | The same |
| Object storage (documents, offloaded payloads, deletion records) | Every object, with its key | The same |
| OpenBao (connection and webhook secrets, payload-codec keys) | Raft snapshots: `bao operator raft snapshot save` | **Not backed up.** The local stack runs OpenBao in dev mode, in memory |

Each backup has a `manifest.json`: every file's SHA-256 and size, and every platform table's exact row count. A restore refuses a backup whose files have changed since.

Payloads in Temporal's databases and in object storage are encrypted with the payload-codec key (#57). A backup is useless without OpenBao's keys, and so is an OpenBao snapshot without its unseal keys. Keep them apart.

## The drill

`scripts/test_backup.py` runs against the local stack, in databases and objects of its own (`AGENT_BUILDER_BACKUP_TESTS=1`):

1. It seeds two tenants: members, credit, a run, and a document each.
2. It backs up the platform database, Temporal's databases, the roles and the tenants' objects.
3. It **deletes one tenant**, as the deletion workflow does, which also records the deletion.
4. It restores into fresh databases. **Every table's row count matches the backup**, the platform works from it (the ledger's balance), and the deleted tenant is back.
5. It **reapplies deletions**, with the real deletion workflow. The tenant is deleted again (rows and document gone, tombstone left), the other tenant is exactly as it was backed up, and reapplying again does nothing.

```bash
AGENT_BUILDER_BACKUP_TESTS=1 uv run pytest scripts/test_backup.py
```

## Backing up the local stack

```bash
uv run python scripts/backup.py backup ./backups/$(date -u +%Y-%m-%dT%H%M)
```

`pg_dump` runs inside each database's own container, so the tools always match the servers.

## Restoring

1. **Stop everything that writes:** the gateway, the workers and Temporal.

   ```bash
   docker compose -f deploy/compose/docker-compose.yaml stop gateway worker temporal
   ```
2. **Restore into fresh databases,** then check them against the backup:

   ```bash
   uv run python scripts/backup.py restore ./backups/<when> --platform-db platform_restored --temporal-suffix _restored
   uv run python scripts/backup.py verify ./backups/<when> --platform-db platform_restored
   ```

   `verify` prints `restored database matches the backup`, or each table whose row count differs.
3. **Swap them in:** rename the live databases aside, and the restored ones into their place (`ALTER DATABASE … RENAME TO …`, as the `platform` and `temporal` users).
4. **Start Temporal and the workers, but not the gateway.**
5. **Reapply deletions** before anyone can use the restored data:

   ```bash
   docker compose -f deploy/compose/docker-compose.yaml exec worker agent-worker reapply-deletions
   ```

   Every tenant deleted since the backup was taken is deleted again, everywhere, by the usual durable workflow. The records it reads (`platform/deletions/<tenant>.json` in object storage) are written when each deletion finishes. They live outside the database, and outside every tenant's prefix, so a database restore can't roll them back.
6. **Start the gateway.**

## Production

- **Databases:** continuous WAL archiving and point-in-time recovery with **pgBackRest** (MIT, ADR 0006), for the platform database and Temporal's. Set the RPO and RTO operationally, and run this drill's checks (row counts, the platform working, deletions reapplied) after each restore test.
- **OpenBao:** raft snapshots on a schedule, stored apart from the database backups.
- **Retention:** a backup older than a deletion holds the deleted data until the backup itself expires. Keep backups no longer than the published retention period. A restore always reapplies deletions (step 5).
