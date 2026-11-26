# Data deletion and retention

How tenant and user deletion reach every store, how long data that's no longer used is kept, and what survives deletion for a bounded time ([§12](../architecture/technical-guide-v2.1.md#memory-rules), [§17](../architecture/technical-guide-v2.1.md#17-security-privacy-and-observability), [#82](https://github.com/Sarathi-Inc/agent-builder/issues/82)).

The code is in [`platform_db.deletion`](../../packages/platform-db/src/platform_db/deletion.py) (the database) and [`agent_worker.deletion`](../../packages/worker/src/agent_worker/deletion.py) (durable workflows on the `platform-maintenance` task queue).

## Deleting a tenant

`agent-worker serve` runs the deletion worker. On the local stack:

```bash
docker compose -f deploy/compose/docker-compose.yaml exec worker agent-worker delete-tenant <tenant-id>
docker compose -f deploy/compose/docker-compose.yaml exec worker agent-worker forget-user <tenant-id> <principal-id>
```

Each starts (or joins) the workflow, waits, and prints what it deleted from each store. From code:

```python
from agent_worker.deletion import delete_tenant

handle = await delete_tenant(client, tenant_id)
summary = await handle.result()  # counts per store
```

| Step | What happens |
| --- | --- |
| 1. Stop | The tenant is marked `deleting`. From that moment the platform refuses its work (`TenantUnavailable`): no runs, uploads, searches or memory writes start. |
| 2. Temporal | Its open runs and ingestions are terminated, and every run with its `AgentTenantId` is deleted. |
| 3. Object storage | Everything under `tenants/<tenant>/` is deleted: document originals, quarantined files, uploads and run files (ADR 0019), and offloaded workflow payloads (#68). |
| 4. Connections and webhooks | Tokens are revoked at providers that support revocation, then every secret under the tenant's path in OpenBao (`connections/<tenant>/`, and `webhooks/<tenant>/` for webhook signing secrets) is deleted, with all its versions. Listing the path also catches a secret left by a failed write. |
| 5. Database | Its rows are deleted from **every table with a `tenant_id`**, found from the database catalog, so tables added later are covered without code changes. |
| 6. Verify | The workflow checks that no rows, objects, runs or connection secrets remain. If something is left, for example a write that raced the start of deletion or a Temporal deletion still in progress, it retries until nothing is. |
| 7. Tombstone | The tenant row stays, with status `deleted`, its name scrubbed and `deleted_at` set, so the ID is never reused and the deletion can be audited. |
| 8. Record | `platform/deletions/<tenant>.json` is written to object storage, outside the database, so restoring an older backup can't bring the tenant back: `agent-worker reapply-deletions` deletes it again ([backup and restore](backup-and-restore.md)). |

Every step is idempotent, and the workflow resumes where it stopped after a crash. Starting a deletion that has already finished joins it rather than running it again.

## Deleting a user

```python
from agent_worker.deletion import forget_principal

await (await forget_principal(client, tenant_id, principal_id)).result()
```

- **Their private documents** are deleted: rows, chunks, vectors and files. A private document is one they uploaded that only they can read; a document an administrator shared only with them stays with the tenant.
- **Their own connections** are revoked at the provider where it supports revocation, and deleted with their secrets.
- **They're removed from the sharing lists** of tenant connections. Shared connections they set up stay with the tenant, with their ID replaced by `deleted-principal`.
- **Their conversations** with chat agents (ADR 0020) are deleted, with their transcripts.
- **Their A2A push configs** (#214) are deleted: the URLs, tokens and credentials they gave for a task's notifications, with the notifications' delivery log.
- **Their uploads** (ADR 0019) are deleted: bytes and rows. Files their runs made go with those runs' retention.
- **Their memories** are deleted.
- **They're removed from the access lists** of every other document.
- **Their principal record** is deleted.
- **Connector write records** stay, because they're the tenant's audit of external effects, but their principal ID is cleared.

The workflow ID is a hash, so Temporal's UI doesn't show who was deleted.

## Deleting a knowledge source

An owner or admin deletes a source with `DELETE /v1/knowledge/sources/{id}` or on the Knowledge page (#219). It's marked `deleting` straight away, so searches stop returning it. A `KnowledgeSourceDeletion` workflow on the `platform-maintenance` queue then removes its files (`tenants/<tenant>/knowledge/<source>/`), then its versions, chunks and vectors. Starting it again joins the same workflow.

## Retention

The `Retention` workflow (schedule it, for example hourly) deletes data no longer in use:

| Data | Kept for | Notes |
| --- | --- | --- |
| Memories | The agent's `memory.retention_days` | Expired memories are never read even before deletion. Also `uv run platform-db expire-memories`. |
| Superseded document versions | 30 days after a newer version is ready | The active version is never expired. |
| Failed document versions | 30 days | |
| Quarantined (malware) versions | 90 days | Kept longer, for review |
| Settled connector write records | 90 days | Confirmed or failed only; uncertain ones and those in manual review are never expired |
| A2A push configs (#214) | 30 days after they're made | Their delivery log goes with them. A client deletes one sooner with `DeleteTaskPushNotificationConfig`. |
| Conversations (ADR 0020) | 30 days after their last message, or the tenant's own setting (1 to 365: `platform-db tenant-limits <tenant> --conversation-retention-days N`) | Their messages, encrypted, go with them. Deleting one (`DELETE /v1/conversations/{id}`) removes its transcript at once; the runs it started keep their records under run retention. |
| Uploads (ADR 0019) | 7 days, unless a run uses them | An upload a run names is kept as long as the run's own files. |
| Run files: files a run's input named, and files its steps made | 35 days | As long as offloaded payloads, so a run's record never names a file that's gone. Refused (infected) files have their bytes deleted at once; the row stays, with the reason, until it expires. |
| Offloaded workflow payloads | 35 days after they were written | **Must exceed the longest a run can last plus Temporal's history retention**, or replaying a long-running run (one waiting days for an approval) would fail. Raise it if your plans allow longer runs. |

The periods are `RetentionInput` fields. Tenants being deleted are skipped: their deletion removes everything.

Retention also **ends runs whose data can't be decrypted any more** (#279): a run's payloads are sealed with a data key OpenBao wraps, and if that key is gone (a development stack reset, a key deleted by hand) no worker can read the run, and it would show "running" for good. A run is ended only when its current workflow task has failed at least 3 times **and** its own input can't be decrypted because the key service refuses the key. An OpenBao outage never counts: those runs wait for the next sweep. Each one is terminated and recorded as `failed`, "its data can't be decrypted: the key that sealed it is gone"; the result's `undecryptable_runs` counts them. Nothing else about the run is deleted early.

## What survives deletion, and for how long

| Where | How long | Why |
| --- | --- | --- |
| Temporal history | Until Temporal finishes the asynchronous delete (seconds to minutes). Closed runs not yet deleted expire with the namespace retention (72 hours locally; set per deployment). | Deletion asks Temporal to delete each run, then waits until none are listed. |
| Offloaded workflow payloads of runs without a tenant | The payload retention period | Runs started without a `RunContext` (local development), and those from before #68, use the shared `payloads/` prefix. Tenant runs never do. |
| Database backups | The backup retention period (recommended: 35 days at most) | Backups are immutable. A restore must re-run pending deletions; the tombstones record which tenants to delete again. |
| Object-storage versioning | The bucket's non-current version expiry | If versioning is on, set a lifecycle rule that expires non-current versions within the backup window. |
| Revoked connections' tokens at the provider | Until the provider expires them | Providers without a revocation endpoint can't be told. The secret is deleted either way, so the platform can't use the token again. |
| Logs and traces | The log retention period | Logs don't contain payload contents (ADR 0005), but may contain IDs. |

Operators should publish these periods in the deployment's privacy policy.
