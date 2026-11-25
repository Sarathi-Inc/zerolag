"""Building a worker for the agent run workflow."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import Any

from temporalio.client import Client
from temporalio.worker import Worker
from temporalio.worker.workflow_sandbox import SandboxedWorkflowRunner, SandboxRestrictions

from .activities import AgentActivities
from .builder.workflow import BuilderActivities, BuilderSessionWorkflow
from .client import DEFAULT_TASK_QUEUE
from .journal import OperationJournal
from .workflow import AgentRunWorkflow, WebhookDeliveryWorkflow


def build_worker(
    client: Client,
    *,
    models: Any = None,
    connectors: Any = None,
    emitter: Any = None,
    journal: OperationJournal | None = None,
    platform: Any = None,
    sandboxes: Any = None,
    ledger: Any = None,
    limits: Any = None,
    runs: Any = None,
    authorizer: Any = None,
    webhooks: Any = None,
    pushes: Any = None,  # A2A push notifications (#214)
    builder_db: Any = None,  # the builder sessions' index (#162)
    builder_pipeline: Any = None,  # a fixed pipeline (tests); else the roles, per turn
    builder_catalog: Any = None,  # the connector catalog the builder chooses from (#163)
    task_queue: str = DEFAULT_TASK_QUEUE,
    max_concurrent_activities: int = 16,
    max_cached_workflows: int = 1000,
    graceful_shutdown: timedelta = timedelta(0),
) -> Worker:
    """A worker that runs agent workflows and the given executors as activities.

    `max_cached_workflows=0` disables the workflow cache, so every workflow task
    replays the run's full history. Tests use it to check determinism on every
    step, and to make a worker restart behave like a fresh worker immediately.

    `graceful_shutdown`: how long a stopping worker lets its steps in flight finish
    before cancelling them. A step cut off fails its run, so `serve` gives a deployed
    worker most of its pod's grace period (#239: workers now scale in and out).
    """
    activities = AgentActivities(
        models=models,
        connectors=connectors,
        emitter=emitter,
        journal=journal,
        platform=platform,
        sandboxes=sandboxes,  # releases a run's sandbox when it ends (#115)
        ledger=ledger,  # holds and settles each billable call (#127)
        limits=limits,  # providers' shared rate and concurrency limits (#129)
        runs=runs,  # the runs index: how each run ended (#139)
        authorizer=authorizer,  # rechecks a run's authorisation once it expires (#141)
        webhooks=webhooks,  # records and delivers webhook events (#142)
        pushes=pushes,  # and A2A push notifications, the same way (#214)
    )
    return Worker(
        client,
        task_queue=task_queue,
        workflows=[AgentRunWorkflow, WebhookDeliveryWorkflow, BuilderSessionWorkflow],
        workflow_runner=workflow_runner(),
        # The builder's turns use the runs' model machinery: the proxy, the ledger, limits.
        activities=[
            *activities.all(),
            *BuilderActivities(activities, builder_db, builder_pipeline, builder_catalog).all(),
        ],
        activity_executor=ThreadPoolExecutor(max_workers=max_concurrent_activities),
        max_concurrent_activities=max_concurrent_activities,
        max_cached_workflows=max_cached_workflows,
        graceful_shutdown_timeout=graceful_shutdown,
    )


def workflow_runner() -> SandboxedWorkflowRunner:
    """Temporal's workflow sandbox, with native modules the codec needs passed through.

    Workflow code never uses them; they're imported only because they share a
    package with it. Use the same runner for a `Replayer`.
    """
    return SandboxedWorkflowRunner(
        restrictions=SandboxRestrictions.default.with_passthrough_modules(
            "cryptography",
            # Tracing (#38): Temporal's interceptor records spans from inside workflows.
            "opentelemetry",
            # Pure, deterministic libraries the workflow validates with. jsonschema and
            # referencing import parts of themselves lazily, after the workflow module's
            # passthrough block; re-imported in every run's sandbox, their copies were
            # kept alive and the worker's heap grew ~5k objects a run, until full GC
            # pauses tripped Temporal's 2s deadlock check.
            "attr",
            "attrs",
            "jsonschema",
            "jsonschema_specifications",
            "referencing",
            "rpds",
        )
    )
