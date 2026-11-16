"""Identity of external write operations (§10).

A *logical operation* is one node instance sending one exact request. Its ID and
the idempotency key given to the provider both include a hash of the canonical
request, so a changed request is a new operation: it can't reuse an earlier
idempotency key or approval.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any


def canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def request_hash(target: str, action: str, payload: Any) -> str:
    """SHA-256 of the canonical request: where it goes, what it does, and its data."""
    body = canonical({"target": target, "action": action, "payload": payload})
    return "sha256:" + hashlib.sha256(body.encode("utf-8")).hexdigest()


def operation_id(execution_id: str, instance: str, req_hash: str) -> str:
    digest = hashlib.sha256(f"{execution_id}\n{instance}\n{req_hash}".encode()).hexdigest()
    return f"op_{digest[:32]}"


def idempotency_key(execution_id: str, instance: str, req_hash: str) -> str:
    """Stable across retries of the same request; different for a changed request."""
    return f"{execution_id}:{instance}:{req_hash.removeprefix('sha256:')[:16]}"
