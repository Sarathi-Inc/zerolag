"""Tenant-scoped workflow IDs (#68).

Platform workflows that belong to a tenant carry its ID in their workflow ID:

    exec_t0193a3f1c2d47e8f9a0b1c2d3e4f5a6b_<rest>

Temporal hands the workflow ID to payload codecs (its serialization context),
so the offloading codec can file a run's large payloads under that tenant's
prefix in object storage, and refuse a reference to another tenant's payload.
Workflow IDs are always set by platform code from trusted context, never from
agent data. Temporal already sees the tenant ID (the `AgentTenantId` search
attribute), so this reveals nothing new.

Tenant deletion workflows are deliberately *not* tenant-scoped: their payloads
must not land under the prefix they're emptying.
"""

from __future__ import annotations

import re
import uuid

_SCOPED = re.compile(r"^[a-z]+_t([0-9a-f]{32})_.")


def scoped_id(kind: str, tenant_id: str, rest: str) -> str:
    """A workflow ID for `kind` (e.g. `exec`, `ingest`) of a tenant."""
    if not re.fullmatch(r"[a-z]+", kind):
        raise ValueError(f"invalid workflow kind {kind!r}")
    if not rest:
        raise ValueError("a scoped workflow ID needs a non-empty rest")
    return f"{kind}_t{uuid.UUID(str(tenant_id)).hex}_{rest}"


def trigger_schedule_id(tenant_id: str, agent_id: str, name: str) -> str:
    """A trigger's Temporal Schedule (ADR 0018). Each firing's workflow ID is this plus
    the scheduled time, so it's the tenant's too."""
    return scoped_id("trg", tenant_id, f"{agent_id}.{name}")


def tenant_of(workflow_id: str | None) -> str | None:
    """The tenant a workflow ID is scoped to, or None."""
    match = _SCOPED.match(workflow_id or "")
    return str(uuid.UUID(match.group(1))) if match else None
