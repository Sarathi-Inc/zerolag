"""The ingestion steps, and the entry point that starts an ingestion (#78)."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
from collections.abc import Sequence
from typing import Any, Protocol

from temporalio import activity
from temporalio.client import Client
from temporalio.common import (
    SearchAttributePair,
    TypedSearchAttributes,
    WorkflowIDConflictPolicy,
    WorkflowIDReusePolicy,
)
from temporalio.exceptions import ApplicationError, WorkflowAlreadyStartedError
from temporalio.worker import Worker

from platform_db.index import Generation, IndexStore
from platform_db.knowledge import PIPELINE, Chunk, KnowledgeStore, StatusConflict, Version

from ..client import TENANT_ID
from ..ids import scoped_id
from ..payloads import ObjectStore
from ..worker import workflow_runner
from .chunker import CHUNKER_VERSION, chunk
from .parser import DocumentNotParseable, Parser
from .scanner import Scanner
from .workflow import (
    REJECTED,
    FailRequest,
    IngestInput,
    IngestionWorkflow,
    ReindexInput,
    ReindexWorkflow,
)

# Everything that shapes the chunks: a change here re-ingests on the next upload.
PIPELINE_VERSION = f"pipeline-v1+{CHUNKER_VERSION}"
TASK_QUEUE = "knowledge-ingestion"
MAX_BYTES = 50 * 1024 * 1024


class Indexer(Protocol):
    """Embeds chunks into the tenant's index generations (`GenerationIndexer`, #79)."""

    async def index_version(
        self, tenant_id: str, source_id: str, version: int, chunks: Sequence[Chunk]
    ) -> None: ...

    async def fill(self, tenant_id: str, generation_id: str, *, batch: int = 64) -> int: ...


def _rejected(reason: str, detail: str, *, quarantine: bool = False) -> ApplicationError:
    return ApplicationError(detail, reason, detail, quarantine, type=REJECTED, non_retryable=True)


def _after(status: str, step: str) -> bool:
    """Has the version already passed `step` (a pipeline status)?"""
    return status in PIPELINE and PIPELINE.index(status) > PIPELINE.index(step)


class KnowledgeActivities:
    def __init__(
        self,
        *,
        store: KnowledgeStore,
        objects: ObjectStore,
        scanner: Scanner,
        parser: Parser,
        indexer: Indexer | None = None,
        index: IndexStore | None = None,
        keys: Any = None,  # encryption.KeyService: originals encrypted at rest (#244)
    ) -> None:
        self.store, self.objects = store, objects
        self.scanner, self.parser, self.indexer = scanner, parser, indexer
        self.index = index
        self.keys = keys

    async def _version(self, inp: IngestInput) -> Version:
        v = await self.store.get_version(inp.tenant_id, inp.source_id, inp.version)
        if v.status in ("failed", "deleting", "deleted"):
            raise _rejected("cancelled", f"the version is {v.status}")
        return v

    async def _original(self, v: Version) -> bytes:
        from ..files import unseal

        sealed = await asyncio.to_thread(self.objects.get, v.object_key)
        # Originals stored before #244 aren't encrypted: read as they are.
        data = await unseal(sealed, self.keys, _aad(v.object_key), legacy_plain=True)
        if hashlib.sha256(data).hexdigest() != v.sha256:
            raise _rejected("integrity", "the stored file doesn't match its checksum")
        return data

    @activity.defn(name="knowledge.scan")
    async def scan(self, inp: IngestInput) -> None:
        v = await self._version(inp)
        if _after(v.status, "scanning"):
            return
        if v.status == "queued":
            v = await self.store.advance(
                inp.tenant_id, inp.source_id, inp.version, expected=["queued"], new="scanning"
            )
        result = await self.scanner.scan(await self._original(v))  # an outage raises: retry
        if not result.clean:
            raise _rejected("malware", result.signature or "infected", quarantine=True)
        await self.store.advance(
            inp.tenant_id, inp.source_id, inp.version, expected=["scanning"], new="parsing"
        )

    @activity.defn(name="knowledge.parse")
    async def parse(self, inp: IngestInput) -> int:
        v = await self._version(inp)
        if _after(v.status, "chunking"):
            return v.chunk_count or 0
        if v.status not in ("parsing", "chunking"):
            raise StatusConflict(f"v{v.version} is {v.status}, not parsing")  # retried later
        try:
            doc = await self.parser.parse(
                await self._original(v), media_type=v.media_type, filename=v.filename
            )
        except DocumentNotParseable as exc:
            raise _rejected("unparseable", str(exc)) from None
        if v.status == "parsing":
            await self.store.advance(
                inp.tenant_id, inp.source_id, inp.version, expected=["parsing"], new="chunking"
            )
        chunks = chunk(doc.blocks)
        if not chunks:
            raise _rejected("empty", "no text could be extracted")
        await self.store.replace_chunks(inp.tenant_id, inp.source_id, inp.version, chunks)
        await self.store.advance(
            inp.tenant_id, inp.source_id, inp.version, expected=["chunking"], new="embedding"
        )
        return len(chunks)

    @activity.defn(name="knowledge.embed")
    async def embed(self, inp: IngestInput) -> None:
        v = await self._version(inp)
        if _after(v.status, "embedding"):
            return
        if self.indexer is not None:  # without one, chunks are stored without vectors
            chunks = await self.store.chunks(inp.tenant_id, inp.source_id, inp.version)
            await self.indexer.index_version(inp.tenant_id, inp.source_id, inp.version, chunks)
        await self.store.advance(
            inp.tenant_id, inp.source_id, inp.version, expected=["embedding"], new="indexing"
        )

    @activity.defn(name="knowledge.activate")
    async def activate(self, inp: IngestInput) -> None:
        await self.store.mark_ready(inp.tenant_id, inp.source_id, inp.version)

    @activity.defn(name="knowledge.fail")
    async def fail(self, req: FailRequest) -> None:
        await self.store.fail(
            req.tenant_id,
            req.source_id,
            req.version,
            reason=req.reason,
            detail=req.detail,
            quarantine=req.quarantine,
        )

    @activity.defn(name="knowledge.fill_generation")
    async def fill_generation(self, inp: ReindexInput) -> int:
        if self.indexer is None:
            raise ApplicationError("this worker has no indexer", non_retryable=True)
        return await self.indexer.fill(inp.tenant_id, inp.generation_id)

    @activity.defn(name="knowledge.activate_generation")
    async def activate_generation(self, inp: ReindexInput) -> None:
        if self.index is None:
            raise ApplicationError("this worker has no index store", non_retryable=True)
        await self.index.activate(inp.tenant_id, inp.generation_id)  # refuses if incomplete

    def all(self) -> list[Any]:
        return [
            self.scan,
            self.parse,
            self.embed,
            self.activate,
            self.fail,
            self.fill_generation,
            self.activate_generation,
        ]


def build_knowledge_worker(
    client: Client,
    activities: KnowledgeActivities,
    *,
    task_queue: str = TASK_QUEUE,
    max_cached_workflows: int = 1000,
    files: Any = None,  # files_scan.FileScanActivities: uploads scanned here too (#244)
) -> Worker:
    from ..files_scan import FileScanWorkflow

    return Worker(
        client,
        task_queue=task_queue,
        workflows=[IngestionWorkflow, ReindexWorkflow, FileScanWorkflow],
        activities=[*activities.all(), *(files.all() if files is not None else [])],
        workflow_runner=workflow_runner(),
        max_cached_workflows=max_cached_workflows,
    )


class DocumentTooLarge(ValueError):
    pass


class Ingestion:
    """Accept an upload: store the original, record a version, start its ingestion."""

    def __init__(
        self,
        client: Client,
        store: KnowledgeStore,
        objects: ObjectStore,
        *,
        task_queue: str = TASK_QUEUE,
        max_bytes: int = MAX_BYTES,
        pipeline_version: str = PIPELINE_VERSION,
        keys: Any = None,  # encryption.KeyService: originals encrypted at rest (#244)
    ) -> None:
        self.client, self.store, self.objects = client, store, objects
        self.keys = keys
        self.task_queue, self.max_bytes = task_queue, max_bytes
        self.pipeline_version = pipeline_version

    async def upload(
        self,
        tenant_id: str,
        source_id: str,
        data: bytes,
        *,
        filename: str | None = None,
        media_type: str | None = None,
    ) -> Version:
        """Idempotent: the same bytes again return the existing version (and resume it)."""
        if len(data) > self.max_bytes:
            raise DocumentTooLarge(f"documents are at most {self.max_bytes} bytes")
        version, _ = await self.store.add_version(
            tenant_id,
            source_id,
            sha256=hashlib.sha256(data).hexdigest(),
            size_bytes=len(data),
            pipeline_version=self.pipeline_version,
            media_type=media_type,
            filename=filename,
        )
        # Always (re)write and (re)start: an earlier attempt may have stopped in between.
        from ..files import seal

        sealed = await seal(data, self.keys, _aad(version.object_key))
        await asyncio.to_thread(self.objects.put, version.object_key, sealed)
        with contextlib.suppress(WorkflowAlreadyStartedError):  # it already finished
            await self.client.start_workflow(
                IngestionWorkflow.run,
                IngestInput(version.tenant_id, version.source_id, version.version),
                id=self.workflow_id(version),
                task_queue=self.task_queue,
                id_conflict_policy=WorkflowIDConflictPolicy.USE_EXISTING,
                id_reuse_policy=WorkflowIDReusePolicy.ALLOW_DUPLICATE_FAILED_ONLY,
                search_attributes=TypedSearchAttributes(
                    [SearchAttributePair(TENANT_ID, version.tenant_id)]
                ),
            )
        return version

    def workflow_id(self, version: Version) -> str:
        """One ingestion per tenant, source, version and pipeline version."""
        digest = hashlib.sha256(
            f"{version.tenant_id}:{version.source_id}:{version.version}:"
            f"{version.pipeline_version}".encode()
        ).hexdigest()
        return scoped_id("ingest", version.tenant_id, digest[:32])


def reindex_id(tenant_id: str, generation_id: str) -> str:
    return scoped_id("reindex", tenant_id, generation_id.replace("-", ""))


async def start_reindex(
    client: Client,
    index: IndexStore,
    tenant_id: str,
    *,
    model: str,
    dimensions: int,
    chunker_version: str = CHUNKER_VERSION,
    activate: bool = True,
    task_queue: str = TASK_QUEUE,
) -> Generation:
    """Start building a new generation for a tenant (idempotent per generation)."""
    generation = await index.start_generation(
        tenant_id, model=model, dimensions=dimensions, chunker_version=chunker_version
    )
    with contextlib.suppress(WorkflowAlreadyStartedError):
        await client.start_workflow(
            ReindexWorkflow.run,
            ReindexInput(tenant_id, generation.id, activate),
            id=reindex_id(tenant_id, generation.id),
            task_queue=task_queue,
            id_conflict_policy=WorkflowIDConflictPolicy.USE_EXISTING,
            search_attributes=TypedSearchAttributes([SearchAttributePair(TENANT_ID, tenant_id)]),
        )
    return generation


def _aad(object_key: str) -> bytes:
    """A knowledge original's ciphertext belongs to its own object key (its tenant,
    source and version): moved anywhere else, it doesn't decrypt."""
    return f"agent-builder/knowledge/v1:{object_key}".encode()
