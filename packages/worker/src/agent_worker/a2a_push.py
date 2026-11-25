"""A2A push notifications: a task's updates, sent where its caller asked (ADR 0016 §6,
amended in #214).

A caller registers a push config for a task (a run) through the gateway: a URL, and
optionally a token and credentials, sealed. When the run waits on a person, needs an
operator, or ends, the run's workflow records the event (as it does for webhooks) and
this records one delivery per config of that run. Each is then attempted by the webhook
delivery workflow: bounded retries, durable backoff, the destination checked again at
every attempt, and the outcome in a delivery log.

**What's sent** (A2A §4.3.3): a `StreamResponse` holding a `statusUpdate`: the task's
state and a short message. Never its output: a client that wants the result reads it
with GetTask, which checks its access at that moment.

    X-A2A-Notification-Token: <the token the config gave, if any>
    Authorization: <scheme> <credentials>     (if the config gave them)
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from .webhooks import Attempt, DestinationPolicy, post_checked

PREFIX = "a2p_"  # a push delivery's ID; a webhook delivery's is whd_
EVENTS = ("run.finished", "run.waiting_for_approval", "run.needs_reconciliation")
# The run's status as an A2A task state: the gateway's own table (agent_gateway.a2a_tasks).
# A run waiting for a person is WORKING, never INPUT_REQUIRED: only a person approves.
STATES = {
    "running": "TASK_STATE_WORKING",
    "waiting": "TASK_STATE_WORKING",
    "needs_reconciliation": "TASK_STATE_WORKING",
    "succeeded": "TASK_STATE_COMPLETED",
    "failed": "TASK_STATE_FAILED",
    "cancelled": "TASK_STATE_CANCELED",
}


def aad(tenant_id: str, run_id: str, config_id: str) -> bytes:
    """What a config's sealed secrets are bound to: moved anywhere else, they don't open."""
    return f"a2a-push:{tenant_id}:{run_id}:{config_id}".encode()


def delivery_id(run_id: str, config_id: str, event_id: str) -> str:
    """Stable per event and config: replays and retries find the same delivery."""
    digest = hashlib.sha256(f"{run_id}:{config_id}:{event_id}".encode()).hexdigest()[:32]
    return PREFIX + digest


def is_push(delivery: str) -> bool:
    return delivery.startswith(PREFIX)


def said(event_type: str, data: dict[str, Any]) -> str:
    """The status message: what the task is waiting on, or how it ended."""
    status = data.get("status")
    if event_type == "run.needs_reconciliation":
        return "waiting on an operator to reconcile an action whose outcome is unknown"
    if event_type == "run.waiting_for_approval":
        approval = data.get("approval") or {}
        roles = " or ".join(approval.get("approver_roles") or ()) or "an approver"
        return f"waiting on a {roles} to approve it in the approvals inbox"
    if status == "succeeded":
        return "the run succeeded: GetTask has its result"
    if status == "cancelled":
        return "the run was cancelled"
    reason = data.get("reason")
    return f"the run failed ({reason})" if reason else "the run failed"


def stream_response(
    *, run_id: str, context_id: str | None, event_type: str, data: dict[str, Any], at: str
) -> dict[str, Any]:
    """The notification: a StreamResponse with one statusUpdate (A2A §4.3.3), as JSON."""
    context = context_id or run_id
    status = "waiting" if event_type == "run.waiting_for_approval" else data.get("status")
    if event_type == "run.needs_reconciliation":
        status = "needs_reconciliation"
    return {
        "statusUpdate": {
            "taskId": run_id,
            "contextId": context,
            "status": {
                "state": STATES.get(str(status), "TASK_STATE_WORKING"),
                "message": {
                    "messageId": f"{run_id}:{event_type}",
                    "role": "ROLE_AGENT",
                    "parts": [{"text": said(event_type, data)}],
                    "taskId": run_id,
                    "contextId": context,
                },
                "timestamp": at,
            },
        }
    }


class PushDeliveries:
    """Records a run's updates for its push configs, and makes each attempt."""

    def __init__(
        self,
        db: Any,
        keys: Any,
        policy: DestinationPolicy | None = None,
        *,
        backoff_seconds: float = 30.0,
    ) -> None:
        """`backoff_seconds`: before the second attempt, as for webhooks (doubling, an
        hour at most)."""
        self.backoff_seconds = backoff_seconds
        self.db = db
        self.keys = keys  # the tenant's transit key: unseals what the gateway sealed
        self.policy = policy or DestinationPolicy()

    async def record(
        self,
        tenant_id: str,
        *,
        event_id: str,
        event_type: str,
        execution_id: str,
        created_at: str,
        data: dict[str, Any],
    ) -> list[str]:
        """One delivery per push config of this run, for the events A2A pushes."""
        if event_type not in EVENTS:
            return []
        ids = []
        async with self.db.tenant(tenant_id) as conn:
            configs = await conn.fetch(
                """SELECT id, context_id FROM a2a_push_configs WHERE tenant_id = app_tenant()
                     AND run_id = $1 AND expires_at > now() ORDER BY created_at, id""",
                execution_id,
            )
            for config in configs:
                payload = stream_response(
                    run_id=execution_id,
                    context_id=config["context_id"],
                    event_type=event_type,
                    data=data,
                    at=created_at,
                )
                did = delivery_id(execution_id, config["id"], event_id)
                await conn.execute(
                    """INSERT INTO a2a_push_deliveries (tenant_id, id, run_id, config_id,
                           event_id, event_type, payload)
                       VALUES (app_tenant(), $1, $2, $3, $4, $5, $6::jsonb)
                       ON CONFLICT (tenant_id, id) DO NOTHING""",
                    did,
                    execution_id,
                    config["id"],
                    event_id,
                    event_type,
                    json.dumps(payload),
                )
                ids.append(did)
        return ids

    async def attempt(self, tenant_id: str, delivery: str, attempt: int) -> Attempt:
        """One attempt, recorded in the log. A deleted config isn't sent to."""
        from .files import FileVaultError, unseal

        async with self.db.tenant(tenant_id) as conn:
            row = await conn.fetchrow(
                """SELECT d.payload, d.status, d.run_id, d.config_id, c.url, c.auth_scheme,
                          c.sealed
                   FROM a2a_push_deliveries d JOIN a2a_push_configs c
                     ON c.tenant_id = d.tenant_id AND c.run_id = d.run_id AND c.id = d.config_id
                   WHERE d.tenant_id = app_tenant() AND d.id = $1""",
                delivery,
            )
        if row is None:
            return Attempt(False, None, "the push config was deleted")
        if row["status"] == "delivered":
            return Attempt(True, None, None)  # an earlier attempt already got through
        headers = {"User-Agent": "agent-builder-a2a"}
        secrets: dict[str, Any] = {}
        if row["sealed"] is not None:
            try:
                opened = await unseal(
                    bytes(row["sealed"]),
                    self.keys,
                    aad(tenant_id, row["run_id"], row["config_id"]),
                )
            except FileVaultError:  # tampered, or moved from another config: never sent
                outcome = Attempt(False, None, "the push config's credentials don't open")
                await self._log(tenant_id, delivery, attempt, outcome)
                return outcome
            secrets = json.loads(opened)
        if secrets.get("token"):
            headers["X-A2A-Notification-Token"] = secrets["token"]
        if row["auth_scheme"] and secrets.get("credentials"):
            headers["Authorization"] = f"{row['auth_scheme']} {secrets['credentials']}"
        payload = row["payload"]
        body = (payload if isinstance(payload, str) else json.dumps(payload)).encode()
        outcome = await post_checked(self.policy, row["url"], headers=headers, body=body)
        await self._log(tenant_id, delivery, attempt, outcome)
        return outcome

    async def _log(self, tenant_id: str, delivery: str, attempt: int, outcome: Attempt) -> None:
        async with self.db.tenant(tenant_id) as conn:
            await conn.execute(
                """UPDATE a2a_push_deliveries SET attempts = greatest(attempts, $2),
                       last_status = $3, last_error = $4, updated_at = now(),
                       status = CASE WHEN $5 THEN 'delivered' ELSE status END,
                       finished_at = CASE WHEN $5 THEN now() ELSE finished_at END
                   WHERE tenant_id = app_tenant() AND id = $1""",
                delivery,
                attempt,
                outcome.status,
                (outcome.error or "")[:500] or None,
                outcome.delivered,
            )

    async def give_up(self, tenant_id: str, delivery: str) -> None:
        async with self.db.tenant(tenant_id) as conn:
            await conn.execute(
                """UPDATE a2a_push_deliveries SET status = 'failed', finished_at = now(),
                       updated_at = now()
                   WHERE tenant_id = app_tenant() AND id = $1 AND status = 'pending'""",
                delivery,
            )
