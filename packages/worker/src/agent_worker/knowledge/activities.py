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

from platform_db.knowledge import PIPELINE, Chunk, KnowledgeStore, StatusConflict, Version

from ..client import TENANT_ID
from ..payloads import ObjectStore
from ..worker import workflow_runner
from .chunker import CHUNKER_VERSION, chunk
from .parser import DocumentNotParseable, Parser
from .scanner import Scanner
from .workflow import REJECTED, FailRequest, IngestInput, IngestionWorkflow

# Everything that shapes the chunks: a change here re-ingests on the next upload.
PIPELINE_VERSION = f"pipeline-v1+{CHUNKER_VERSION}"
TASK_QUEUE = "knowledge-ingestion"
MAX_BYTES = 50 * 1024 * 1024


class Embedder(Protocol):
    """Index generations and vectors arrive in #79; until then this step is a pass."""

    async def index(
        self, tenant_id: str, source_id: str, version: int, chunks: Sequence[Chunk]
    ) -> None: ...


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
        embedder: Embedder | None = None,
    ) -> None:
        self.store, self.objects = store, objects
        self.scanner, self.parser, self.embedder = scanner, parser, embedder

    async def _version(self, inp: IngestInput) -> Version:
        v = await self.store.get_version(inp.tenant_id, inp.source_id, inp.version)
        if v.status in ("failed", "deleting", "deleted"):
            raise _rejected("cancelled", f"the version is {v.status}")
        return v

    async def _original(self, v: Version) -> bytes:
        data = await asyncio.to_thread(self.objects.get, v.object_key)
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
        if self.embedder is not None:
            chunks = await self.store.chunks(inp.tenant_id, inp.source_id, inp.version)
            await self.embedder.index(inp.tenant_id, inp.source_id, inp.version, chunks)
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

    def all(self) -> list[Any]:
        return [self.scan, self.parse, self.embed, self.activate, self.fail]


def build_knowledge_worker(
    client: Client,
    activities: KnowledgeActivities,
    *,
    task_queue: str = TASK_QUEUE,
    max_cached_workflows: int = 1000,
) -> Worker:
    return Worker(
        client,
        task_queue=task_queue,
        workflows=[IngestionWorkflow],
        activities=activities.all(),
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
    ) -> None:
        self.client, self.store, self.objects = client, store, objects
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
        await asyncio.to_thread(self.objects.put, version.object_key, data)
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
        return f"ingest_{digest[:32]}"
