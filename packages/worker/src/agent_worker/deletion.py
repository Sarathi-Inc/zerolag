"""Deleting tenants and users across every store, and retention (§12, §17, #82).

Durable workflows on the `platform-maintenance` task queue, so a deletion that
is interrupted resumes where it stopped. Every step is idempotent.

**Tenant deletion** (`delete_tenant`):

1. Mark the tenant `deleting`. From then on the platform refuses its work:
   no runs, uploads or searches start.
2. Temporal: terminate its open runs and ingestions, and delete their
   histories (found by the `AgentTenantId` search attribute).
3. Object storage: delete everything under `tenants/<tenant>/`.
4. Connections (#99): revoke tokens at providers that support it, and delete
   every secret under the tenant's path in OpenBao.
5. Database: delete its rows from every table with a `tenant_id`.
6. Verify nothing is left in any of them, then leave a tombstone.

**User deletion** (`forget_principal`): the documents they uploaded that only
they could read (rows, vectors and files), their own connections (revoked at
the provider, secrets deleted) and their place in shared ones, their memories, their place in
other documents' access lists, their principal record, and their ID on
connector write records.

**Retention** (`RetentionWorkflow`): expired memories, superseded and failed
document versions (with their files), and settled connector write records.

Offloaded workflow payloads live under `tenants/<tenant>/payloads/` (#68), so
tenant deletion removes them with the tenant's other files, and retention
expires them. Temporal's namespace retention and backup expiry bound how long
deleted data survives elsewhere: see docs/operations/data-deletion.md.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import time
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from temporalio import activity, workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ApplicationError

with workflow.unsafe.imports_passed_through():
    from temporalio.client import Client, WorkflowExecutionStatus
    from temporalio.common import WorkflowIDConflictPolicy, WorkflowIDReusePolicy
    from temporalio.exceptions import WorkflowAlreadyStartedError
    from temporalio.worker import Worker

from .ids import scoped_id

TASK_QUEUE = "platform-maintenance"
CONNECTIONS_PATCH = "deletion-connections-v1"
WEBHOOKS_PATCH = "deletion-webhooks-v1"
SCHEDULES_PATCH = "deletion-schedules-v1"  # triggers' Temporal Schedules (ADR 0018)
_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=2), maximum_interval=timedelta(minutes=5), maximum_attempts=0
)


@dataclass
class TenantDeletionInput:
    tenant_id: str


@dataclass
class PrincipalDeletionInput:
    tenant_id: str
    principal_id: str


@dataclass
class SourceDeletionInput:
    tenant_id: str
    source_id: str


@dataclass
class RetentionInput:
    superseded_versions: int = 30
    failed_versions: int = 30
    quarantined_versions: int = 90
    settled_operations: int = 90
    # Offloaded workflow payloads (#68). Must be longer than the longest run can
    # last plus Temporal's history retention, or replaying a long run would fail.
    payloads: int = 35


@dataclass
class Summary:
    counts: dict[str, int] = field(default_factory=dict)


def tenant_prefix(tenant_id: str) -> str:
    return f"tenants/{tenant_id}/"


# --- workflows ---------------------------------------------------------------------------


async def _step(name: str, arg: Any) -> Any:
    return await workflow.execute_activity(
        name, arg, start_to_close_timeout=timedelta(minutes=30), retry_policy=_RETRY
    )


@workflow.defn(name="TenantDeletion")
class TenantDeletionWorkflow:
    @workflow.run
    async def run(self, inp: TenantDeletionInput) -> dict[str, int]:
        counts: dict[str, int] = {}
        await _step("deletion.tenant_begin", inp)
        counts["temporal_runs"] = await _step("deletion.tenant_runs", inp)
        counts["objects"] = await _step("deletion.tenant_objects", inp)
        if workflow.patched(CONNECTIONS_PATCH):
            counts["connection_secrets"] = await _step("deletion.tenant_connections", inp)
        if workflow.patched(WEBHOOKS_PATCH):
            counts["webhook_secrets"] = await _step("deletion.tenant_webhooks", inp)
        if workflow.patched(SCHEDULES_PATCH):
            counts["schedules"] = await _step("deletion.tenant_schedules", inp)
        for table, n in (await _step("deletion.tenant_rows", inp)).items():
            counts[f"rows.{table}"] = n
        await _step("deletion.tenant_verify", inp)  # retries until nothing is left
        await _step("deletion.tenant_finish", inp)
        return counts


@workflow.defn(name="PrincipalDeletion")
class PrincipalDeletionWorkflow:
    @workflow.run
    async def run(self, inp: PrincipalDeletionInput) -> dict[str, int]:
        return await _step("deletion.principal_forget", inp)


@workflow.defn(name="KnowledgeSourceDeletion")
class SourceDeletionWorkflow:
    """One knowledge source, when an admin deletes it (#219): its files, then its rows
    (versions, chunks, vectors). Retrieval stops serving it as soon as it's marked."""

    @workflow.run
    async def run(self, inp: SourceDeletionInput) -> dict[str, int]:
        return await _step("deletion.source", inp)


@workflow.defn(name="Retention")
class RetentionWorkflow:
    @workflow.run
    async def run(self, inp: RetentionInput) -> dict[str, int]:
        return await _step("deletion.retention", inp)


# --- activities ---------------------------------------------------------------------------


class DeletionActivities:
    def __init__(
        self,
        *,
        deletion: Any,  # platform_db.deletion.Deletion
        objects: Any,  # an object store with list_prefix and delete_prefix
        memory: Any = None,  # platform_db.memory.MemoryStore, for retention
        client: Client | None = None,  # to delete Temporal runs
        connections: Any = None,  # agent_connections.ConnectionService, for their secrets
        webhook_secrets: Any = None,  # the `webhooks` KV mount: webhook signing secrets
    ) -> None:
        self.deletion, self.objects, self.memory, self.client = deletion, objects, memory, client
        self.connections = connections
        self.webhook_secrets = webhook_secrets

    @activity.defn(name="deletion.tenant_begin")
    async def tenant_begin(self, inp: TenantDeletionInput) -> None:
        await self.deletion.begin_tenant(inp.tenant_id)

    @activity.defn(name="deletion.tenant_runs")
    async def tenant_runs(self, inp: TenantDeletionInput) -> int:
        return await self._delete_runs(inp.tenant_id)

    @activity.defn(name="deletion.tenant_objects")
    async def tenant_objects(self, inp: TenantDeletionInput) -> int:
        return await asyncio.to_thread(self.objects.delete_prefix, tenant_prefix(inp.tenant_id))

    @activity.defn(name="deletion.tenant_connections")
    async def tenant_connections(self, inp: TenantDeletionInput) -> int:
        if self.connections is None:
            return 0
        return await self.connections.delete_tenant_secrets(inp.tenant_id)

    @activity.defn(name="deletion.tenant_webhooks")
    async def tenant_webhooks(self, inp: TenantDeletionInput) -> int:
        """Every webhook signing secret of the tenant (#142), found by listing its path."""
        if self.webhook_secrets is None:
            return 0
        paths = await self.webhook_secrets.list(inp.tenant_id)
        for path in paths:
            await self.webhook_secrets.delete(path)
        return len(paths)

    @activity.defn(name="deletion.tenant_schedules")
    async def tenant_schedules(self, inp: TenantDeletionInput) -> int:
        """Its triggers' schedules: a deleted tenant's agents mustn't keep firing."""
        found = await self.deletion.triggers(inp.tenant_id, deleting=True)
        return await self._delete_schedules(inp.tenant_id, found)

    async def _delete_files(self, tenant_id: str, file_ids: list[str]) -> int:
        """Files (ADR 0019 §8): their bytes, then their rows."""
        from .files import file_folder

        for file_id in file_ids:
            await asyncio.to_thread(self.objects.delete_prefix, file_folder(tenant_id, file_id))
        return await self.deletion.delete_file_rows(tenant_id, file_ids) if file_ids else 0

    async def _delete_schedules(self, tenant_id: str, triggers: list[tuple[str, str]]) -> int:
        from temporalio.service import RPCError

        from .ids import trigger_schedule_id

        if self.client is None:
            return 0
        for agent_id, name in triggers:
            handle = self.client.get_schedule_handle(trigger_schedule_id(tenant_id, agent_id, name))
            try:
                await handle.delete()
            except RPCError as exc:
                if "not found" not in str(exc).lower():
                    raise
        return len(triggers)

    @activity.defn(name="deletion.tenant_rows")
    async def tenant_rows(self, inp: TenantDeletionInput) -> dict[str, int]:
        return await self.deletion.delete_tenant_rows(inp.tenant_id)

    @activity.defn(name="deletion.tenant_verify")
    async def tenant_verify(self, inp: TenantDeletionInput) -> None:
        rows = await self.deletion.remaining_rows(inp.tenant_id)
        objects = await asyncio.to_thread(self.objects.list_prefix, tenant_prefix(inp.tenant_id))
        runs = await self._runs(inp.tenant_id)
        secrets = (
            await self.connections.remaining_secrets(inp.tenant_id) if self.connections else []
        )
        if secrets:
            # A connection created as deletion began: delete again before checking.
            await self.connections.delete_tenant_secrets(inp.tenant_id)
        hooks = await self.webhook_secrets.list(inp.tenant_id) if self.webhook_secrets else []
        if hooks:
            await self.tenant_webhooks(inp)
        if any(r.status == WorkflowExecutionStatus.RUNNING for r in runs):
            # A run that raced the start of deletion: terminate and delete it too.
            # Closed runs are already being deleted; Temporal does that asynchronously
            # (tens of seconds), and asking again would only restart the wait.
            await self._delete_runs(inp.tenant_id, running_only=True)
        if rows or objects or runs or secrets or hooks:
            raise ApplicationError(
                f"left behind: rows {rows}, {len(objects)} objects, {len(runs)} runs, "
                f"{len(secrets)} connection secrets, {len(hooks)} webhook secrets; retrying"
            )

    @activity.defn(name="deletion.tenant_finish")
    async def tenant_finish(self, inp: TenantDeletionInput) -> None:
        await self.deletion.finish_tenant(inp.tenant_id)
        await asyncio.to_thread(record_deletion, self.objects, inp.tenant_id)

    @activity.defn(name="deletion.source")
    async def source(self, inp: SourceDeletionInput) -> dict[str, int]:
        files = await asyncio.to_thread(
            self.objects.delete_prefix,
            f"{tenant_prefix(inp.tenant_id)}knowledge/{inp.source_id}/",
        )
        await self.deletion.delete_source_rows(inp.tenant_id, inp.source_id)
        return {"files": files}

    @activity.defn(name="deletion.principal_forget")
    async def principal_forget(self, inp: PrincipalDeletionInput) -> dict[str, int]:
        private = await self.deletion.private_sources(inp.tenant_id, inp.principal_id)
        files = 0
        for source_id in private:
            files += await asyncio.to_thread(
                self.objects.delete_prefix,
                f"{tenant_prefix(inp.tenant_id)}knowledge/{source_id}/",
            )
            await self.deletion.delete_source_rows(inp.tenant_id, source_id)
        connections = {}
        if self.connections is not None:
            connections = await self.connections.forget_principal(inp.tenant_id, inp.principal_id)
        # Their uploads (ADR 0019 §8): bytes and rows.
        uploads = await self._delete_files(
            inp.tenant_id, await self.deletion.uploads_of(inp.tenant_id, inp.principal_id)
        )
        # Triggers they own: their schedules now, their rows with the rest below.
        await self._delete_schedules(
            inp.tenant_id, await self.deletion.triggers(inp.tenant_id, inp.principal_id)
        )
        counts = await self.deletion.forget_principal_rows(inp.tenant_id, inp.principal_id)
        conversations = await self.deletion.delete_conversations_of(  # ADR 0020 §4
            inp.tenant_id, inp.principal_id
        )
        pushes = await self.deletion.delete_push_configs_of(inp.tenant_id, inp.principal_id)
        return {
            "uploads": uploads,
            "conversations": conversations,
            "push_configs": pushes,  # A2A (#214)
            "private_documents": len(private),
            "files": files,
            **{f"connections.{k}": v for k, v in connections.items()},
            **counts,
        }

    @activity.defn(name="deletion.retention")
    async def retention(self, inp: RetentionInput) -> dict[str, int]:
        from platform_db import TenantUnavailable
        from platform_db.deletion import RetentionPolicy

        from .payloads import payload_prefix

        policy = RetentionPolicy(
            inp.superseded_versions,
            inp.failed_versions,
            inp.quarantined_versions,
            inp.settled_operations,
        )
        counts = {"memories": 0, "versions": 0, "files": 0, "operations": 0, "payloads": 0,
                  "run_files": 0, "conversations": 0, "push_configs": 0,
                  "undecryptable_runs": 0}  # fmt: skip
        cutoff = time.time() - inp.payloads * 86400
        if self.memory is not None:
            counts["memories"] = await self.memory.expire()
        for tenant in await self.deletion.tenants():
            try:
                for source_id, version in await self.deletion.expired_versions(tenant, policy):
                    counts["files"] += await asyncio.to_thread(
                        self.objects.delete_prefix,
                        f"{tenant_prefix(tenant)}knowledge/{source_id}/v{version}/",
                    )
                    await self.deletion.delete_version_rows(tenant, source_id, version)
                    counts["versions"] += 1
                counts["operations"] += await self.deletion.expire_operations(tenant, policy)
                counts["run_files"] += await self._delete_files(
                    tenant, await self.deletion.expired_files(tenant)
                )
                counts["conversations"] += await self.deletion.expire_conversations(tenant)
                counts["push_configs"] += await self.deletion.expire_push_configs(tenant)
                counts["payloads"] += await asyncio.to_thread(
                    self.objects.delete_older_than, payload_prefix(tenant), cutoff
                )
            except TenantUnavailable:
                continue  # being deleted
        # Payloads of runs without a tenant, and from before #68.
        counts["payloads"] += await asyncio.to_thread(
            self.objects.delete_older_than, "payloads/sha256/", cutoff
        )
        if self.client is not None:  # runs stuck on data no key opens (#279)
            from platform_db.runs import RunIndex

            from .undecryptable import end_undecryptable

            counts["undecryptable_runs"] = await end_undecryptable(
                self.client, RunIndex(self.deletion.db)
            )
        return counts

    def all(self) -> list[Any]:
        return [
            self.tenant_begin,
            self.tenant_runs,
            self.tenant_objects,
            self.tenant_connections,
            self.tenant_webhooks,
            self.tenant_schedules,
            self.tenant_rows,
            self.tenant_verify,
            self.tenant_finish,
            self.principal_forget,
            self.source,
            self.retention,
        ]

    # Temporal: the tenant's runs and ingestions carry its ID as AgentTenantId.

    async def _runs(self, tenant_id: str) -> list[Any]:
        if self.client is None:
            return []
        query = f"AgentTenantId = '{tenant_id}'"  # a canonical UUID: nothing to escape
        return [w async for w in self.client.list_workflows(query)]

    async def _delete_runs(self, tenant_id: str, *, running_only: bool = False) -> int:
        from temporalio.api.common.v1 import WorkflowExecution
        from temporalio.api.workflowservice.v1 import DeleteWorkflowExecutionRequest

        if self.client is None:
            return 0
        deleted = 0
        for run in await self._runs(tenant_id):
            if running_only and run.status != WorkflowExecutionStatus.RUNNING:
                continue
            if run.status == WorkflowExecutionStatus.RUNNING:
                with contextlib.suppress(Exception):  # it may finish meanwhile
                    await self.client.get_workflow_handle(run.id, run_id=run.run_id).terminate(
                        "tenant deleted"
                    )
            await self.client.workflow_service.delete_workflow_execution(
                DeleteWorkflowExecutionRequest(
                    namespace=self.client.namespace,
                    workflow_execution=WorkflowExecution(workflow_id=run.id, run_id=run.run_id),
                )
            )
            deleted += 1
        return deleted


# --- starting them -------------------------------------------------------------------------


# --- deletions outlive restores (#39) -----------------------------------------------------

DELETIONS = "platform/deletions/"


def record_deletion(objects: Any, tenant_id: str) -> None:
    """Note a finished tenant deletion outside the database, and outside every tenant's
    prefix: a backup restored later would bring the tenant back, and this note is how
    `reapply_deletions` finds it to delete it again (technical guide §12)."""
    import datetime as _dt

    body = {"tenant_id": tenant_id, "deleted_at": _dt.datetime.now(_dt.UTC).isoformat()}
    objects.put(f"{DELETIONS}{tenant_id}.json", json.dumps(body).encode())


async def reapply_deletions(
    db: Any, objects: Any, client: Client, *, task_queue: str = TASK_QUEUE
) -> list[str]:
    """After a restore: delete again every tenant deleted since the backup was taken. The
    tenants it started deleting; each deletion is the usual durable workflow, and joins
    one already running."""
    from platform_db import tenant_uuid

    recorded = await asyncio.to_thread(objects.list_prefix, DELETIONS)
    tenants = [key[len(DELETIONS) :].removesuffix(".json") for key in recorded]
    started = []
    async with db.pool.acquire() as conn:
        statuses = {
            str(r["id"]): r["status"]
            for r in await conn.fetch(
                "SELECT id, status FROM tenants WHERE id = ANY($1::uuid[])",
                [str(tenant_uuid(t)) for t in tenants],
            )
        }
    for tenant in tenants:
        if statuses.get(str(tenant_uuid(tenant)), "deleted") != "deleted":
            await delete_tenant(client, tenant, task_queue=task_queue)
            started.append(tenant)
    return started


def build_deletion_worker(
    client: Client,
    activities: DeletionActivities,
    *,
    task_queue: str = TASK_QUEUE,
    max_cached_workflows: int = 1000,
) -> Worker:
    from .worker import workflow_runner

    return Worker(
        client,
        task_queue=task_queue,
        workflows=[
            TenantDeletionWorkflow,
            PrincipalDeletionWorkflow,
            SourceDeletionWorkflow,
            RetentionWorkflow,
        ],
        activities=activities.all(),
        workflow_runner=workflow_runner(),
        max_cached_workflows=max_cached_workflows,
    )


async def _start(client: Client, wf: Any, arg: Any, wid: str, task_queue: str) -> Any:
    with contextlib.suppress(WorkflowAlreadyStartedError):
        await client.start_workflow(
            wf,
            arg,
            id=wid,
            task_queue=task_queue,
            id_conflict_policy=WorkflowIDConflictPolicy.USE_EXISTING,
            # A finished deletion is joined, never run again.
            id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
        )
    return client.get_workflow_handle(wid)


async def delete_tenant(client: Client, tenant_id: str, *, task_queue: str = TASK_QUEUE) -> Any:
    """Start (or join) the deletion of a tenant. Returns the workflow handle."""
    from platform_db import tenant_uuid

    tid = tenant_uuid(tenant_id)
    return await _start(
        client,
        TenantDeletionWorkflow.run,
        TenantDeletionInput(tid),
        f"delete-tenant-{tid}",
        task_queue,
    )


async def forget_principal(
    client: Client, tenant_id: str, principal_id: str, *, task_queue: str = TASK_QUEUE
) -> Any:
    """Start (or join) deleting a user's data in a tenant. Returns the workflow handle."""
    from platform_db import tenant_uuid

    tid = tenant_uuid(tenant_id)
    digest = hashlib.sha256(f"{tid}:{principal_id}".encode()).hexdigest()[:32]
    return await _start(
        client,
        PrincipalDeletionWorkflow.run,
        PrincipalDeletionInput(tid, principal_id),
        scoped_id("forget", tid, digest),  # the ID doesn't reveal who
        task_queue,
    )


async def delete_source(
    client: Client, tenant_id: str, source_id: str, *, task_queue: str = TASK_QUEUE
) -> Any:
    """Start (or join) deleting one knowledge source (#219). Mark it `deleting` first
    (`KnowledgeStore.mark_deleting`), so retrieval stops serving it at once."""
    from platform_db import tenant_uuid

    tid = tenant_uuid(tenant_id)
    return await _start(
        client,
        SourceDeletionWorkflow.run,
        SourceDeletionInput(tid, source_id),
        scoped_id("dropsource", tid, source_id.replace("-", "")),
        task_queue,
    )
