"""Runs whose data can't be decrypted any more end as failed (#279).

A run's Temporal payloads are encrypted with a data key that OpenBao wraps (ADR 0006).
If that key is gone (a development stack reset, a key deleted by hand), no worker can
read the run: each workflow task fails on decoding, Temporal retries it for ever, and
the run shows "running" for good.

Retention sweeps for them. A run is ended only when both hold:
- **It's stuck:** its current workflow task has failed at least `MIN_ATTEMPTS` times. A
  run waiting for an approval or a timer has no failing task, and is never looked at.
- **Its own data can't be decrypted:** its input, the first thing in its history, is
  decoded with the deployment's codec, and the key service refuses the key. OpenBao
  being unreachable is an outage, not a lost key: that run is left for the next sweep.

It's then terminated, with the reason, and recorded as failed with the same reason.
Nothing about it is deleted: retention removes it later, as any other run.
"""

from __future__ import annotations

import logging
from typing import Any

log = logging.getLogger(__name__)

MIN_ATTEMPTS = 3
REASON = "its data can't be decrypted: the key that sealed it is gone"
QUERY = "WorkflowType = 'AgentRun' AND ExecutionStatus = 'Running'"


async def end_undecryptable(
    client: Any, index: Any, *, min_attempts: int = MIN_ATTEMPTS, limit: int = 500
) -> int:
    """End each running run that's stuck on data no key opens. How many it ended."""
    from .client import TENANT_ID

    ended = 0
    async for found in client.list_workflows(QUERY, limit=limit):
        tenant = found.typed_search_attributes.get(TENANT_ID)
        if not tenant:
            continue
        handle = client.get_workflow_handle(found.id, run_id=found.run_id)
        described = (await handle.describe()).raw_description
        if not described.HasField("pending_workflow_task"):
            continue  # waiting (an approval, a timer) or working: not stuck
        if described.pending_workflow_task.attempt < min_attempts:
            continue
        if not await undecryptable(client, found.id, found.run_id):
            continue
        await handle.terminate(reason=REASON)
        await index.finished(tenant, found.id, "failed", REASON)
        log.warning("ended run %s of tenant %s: %s", found.id, tenant, REASON)
        ended += 1
    return ended


async def undecryptable(client: Any, workflow_id: str, run_id: str | None) -> bool:
    """The run's input can't be decrypted: the key service refuses its key. False when
    it decrypts, has no input, or the key service can't be reached (try again later)."""
    from temporalio.api.common.v1 import WorkflowExecution
    from temporalio.api.workflowservice.v1 import GetWorkflowExecutionHistoryRequest
    from temporalio.converter import WithSerializationContext, WorkflowSerializationContext

    from .encryption import KeyServiceUnavailable, PayloadDecryptionError

    codec = client.data_converter.payload_codec
    if codec is None:
        return False
    history = await client.workflow_service.get_workflow_execution_history(
        GetWorkflowExecutionHistoryRequest(
            namespace=client.namespace,
            execution=WorkflowExecution(workflow_id=workflow_id, run_id=run_id or ""),
            maximum_page_size=1,
        )
    )
    if not history.history.events:
        return False
    started = history.history.events[0].workflow_execution_started_event_attributes
    payloads = list(started.input.payloads)
    if not payloads:
        return False
    if isinstance(codec, WithSerializationContext):
        codec = codec.with_context(
            WorkflowSerializationContext(namespace=client.namespace, workflow_id=workflow_id)
        )
    try:
        await codec.decode(payloads)
    except PayloadDecryptionError:
        return True
    except KeyServiceUnavailable:
        return False  # an outage: the key may well still be there
    return False
