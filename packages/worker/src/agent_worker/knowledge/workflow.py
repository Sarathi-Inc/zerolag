"""Knowledge ingestion as a durable workflow, separate from agent runs (§12, #78).

    queued → scanning → parsing → chunking → embedding → indexing → ready

Each step is an activity that moves the version's status with a
compare-and-set and skips work already done, so retries and duplicate runs
are harmless. Outages (scanner, parser) are retried with backoff; the version
just waits in its current status and is never indexed unscanned. A rejected
document (malware, unparseable, empty) fails the version for good. A failed
version never becomes the source's active version, so retrieval keeps serving
the last ready one.

The workflow carries only IDs. File contents and chunks go straight between
object storage, the services and the database, never through Temporal history.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError, ApplicationError

REJECTED = "DocumentRejected"  # the document itself is the problem: don't retry
STEPS = ("knowledge.scan", "knowledge.parse", "knowledge.embed", "knowledge.activate")


@dataclass
class IngestInput:
    tenant_id: str
    source_id: str
    version: int


@dataclass
class FailRequest:
    tenant_id: str
    source_id: str
    version: int
    reason: str
    detail: str = ""
    quarantine: bool = False


@dataclass
class ReindexInput:
    tenant_id: str
    generation_id: str
    activate: bool = True  # switch to the generation once it's complete
    batches_done: int = 0


@workflow.defn(name="KnowledgeReindex")
class ReindexWorkflow:
    """Fill a building generation with vectors, then (optionally) switch to it (#79)."""

    @workflow.run
    async def run(self, inp: ReindexInput) -> str:
        retry = RetryPolicy(
            initial_interval=timedelta(seconds=2),
            maximum_interval=timedelta(minutes=5),
            maximum_attempts=0,  # an embedding server outage just waits
        )
        while True:
            embedded = await workflow.execute_activity(
                "knowledge.fill_generation",
                inp,
                start_to_close_timeout=timedelta(minutes=10),
                retry_policy=retry,
            )
            if not embedded:
                break
            inp.batches_done += 1
            if inp.batches_done % 500 == 0:  # keep the history short on big tenants
                workflow.continue_as_new(inp)
        if not inp.activate:
            return "complete"
        await workflow.execute_activity(
            "knowledge.activate_generation",
            inp,
            start_to_close_timeout=timedelta(minutes=1),
            retry_policy=retry,
        )
        return "active"


@workflow.defn(name="KnowledgeIngestion")
class IngestionWorkflow:
    @workflow.run
    async def run(self, inp: IngestInput) -> str:
        for step in STEPS:
            try:
                await workflow.execute_activity(
                    step,
                    inp,
                    start_to_close_timeout=timedelta(minutes=10),
                    retry_policy=RetryPolicy(
                        initial_interval=timedelta(seconds=2),
                        maximum_interval=timedelta(minutes=5),
                        maximum_attempts=0,  # outages wait; rejections are non-retryable
                        non_retryable_error_types=[REJECTED],
                    ),
                )
            except ActivityError as exc:
                cause = exc.cause
                reason, detail, quarantine = "internal_error", str(cause or exc), False
                if isinstance(cause, ApplicationError) and cause.type == REJECTED:
                    reason, detail, quarantine = cause.details or (reason, detail, False)
                await workflow.execute_activity(
                    "knowledge.fail",
                    FailRequest(
                        inp.tenant_id, inp.source_id, inp.version, reason, detail, quarantine
                    ),
                    start_to_close_timeout=timedelta(minutes=1),
                    retry_policy=RetryPolicy(maximum_attempts=0),
                )
                return "failed"
        return "ready"
