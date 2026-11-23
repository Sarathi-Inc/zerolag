"""The builder's API: chat-builder sessions (ADR 0013 §3, §6, #162).

A session is a durable workflow (`agent_worker.builder`). Here it's started, talked to,
read, and its draft published, through the usual publishing: strict validation,
pricing, signing and releases. The builder itself never publishes.

Who sees a session: the person who started it, and the tenant's owners. To anyone else
(another tenant included) it doesn't exist.
"""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from typing import Any

from .identity import Identity
from .registry import require


class SessionNotFound(Exception):
    pass


class SessionClosed(Exception):
    pass


class GrantsChanged(Exception):
    """The draft's grants aren't the ones the user confirmed: show them again."""

    def __init__(self, digest: str | None) -> None:
        super().__init__("the draft's permissions changed since you confirmed them")
        self.digest = digest


class TurnPending(Exception):
    """The turn goes on, past the request's budget: answer 202, and where to look."""

    def __init__(self, view: dict[str, Any]) -> None:
        super().__init__("the turn is still running")
        self.view = view


class BuilderSessions:
    def __init__(
        self,
        db: Any,
        client: Any,  # temporalio Client, with the platform's data converter
        registry: Any,
        *,
        task_queue: str,
        budget_credits: float = 5.0,
        sync_budget: float = 120.0,
    ) -> None:
        self.db, self.client, self.registry = db, client, registry
        self.task_queue = task_queue
        self.budget_credits = budget_credits
        self.sync_budget = sync_budget

    async def create(self, identity: Identity) -> dict[str, Any]:
        from temporalio.common import SearchAttributePair, TypedSearchAttributes

        from agent_worker.builder.workflow import BuilderSessionWorkflow, SessionStart
        from agent_worker.client import TENANT_ID
        from agent_worker.ids import scoped_id

        require(identity, "publish")  # who may make agents may build them
        session_id = scoped_id("bld", identity.tenant_id, uuid.uuid4().hex)
        async with self.db.tenant(identity.tenant_id) as conn:
            await conn.execute(
                """INSERT INTO builder_sessions (tenant_id, id, principal_id)
                   VALUES (app_tenant(), $1, $2)""",
                session_id,
                identity.principal_id,
            )
        rates = self.registry.rates
        await self.client.start_workflow(
            BuilderSessionWorkflow.run,
            SessionStart(
                identity.tenant_id,
                session_id,
                identity.principal_id,
                rates=rates.as_dict() if rates is not None else None,  # pinned, like a run's
                budget_credits=self.budget_credits,
            ),
            id=session_id,
            task_queue=self.task_queue,
            # Tenant deletion finds a tenant's sessions, as it finds its runs (#82).
            search_attributes=TypedSearchAttributes(
                [SearchAttributePair(TENANT_ID, identity.tenant_id)]
            ),
        )
        return {"id": session_id, "status": "open", "budget_credits": self.budget_credits}

    async def _row(self, identity: Identity, session_id: str) -> Any:
        require(identity, "publish")
        async with self.db.tenant(identity.tenant_id) as conn:
            row = await conn.fetchrow(
                "SELECT * FROM builder_sessions WHERE tenant_id = app_tenant() AND id = $1",
                session_id,
            )
        if row is None:
            raise SessionNotFound(session_id)
        if row["principal_id"] != identity.principal_id and "owner" not in identity.roles:
            raise SessionNotFound(session_id)  # someone else's looks like no one's
        return row

    async def get(self, identity: Identity, session_id: str) -> dict[str, Any]:
        from agent_worker.builder.workflow import BuilderSessionWorkflow

        row = await self._row(identity, session_id)
        state = await self.client.get_workflow_handle(session_id).query(
            BuilderSessionWorkflow.state
        )
        return _view(row, state, self.registry.catalog)

    async def message(self, identity: Identity, session_id: str, text: str) -> dict[str, Any]:
        from temporalio.client import WorkflowUpdateStage

        from agent_worker.builder.workflow import BuilderSessionWorkflow

        row = await self._row(identity, session_id)
        if row["status"] != "open":
            raise SessionClosed(f"this session is {row['status']}")
        from temporalio.client import WorkflowUpdateFailedError
        from temporalio.service import RPCError

        handle = self.client.get_workflow_handle(session_id)
        try:
            update = await handle.start_update(
                BuilderSessionWorkflow.message, text, wait_for_stage=WorkflowUpdateStage.ACCEPTED
            )
        except (RPCError, WorkflowUpdateFailedError):
            # The workflow has ended (seven idle days) though its index says open.
            if await _ended(handle):
                await self._mark(identity, session_id, "closed")
                raise SessionClosed("this session ended after a week without messages") from None
            raise
        # Wait for the turn up to the request's budget. Cancelling the wait doesn't cancel
        # the turn: it carries on, durably, and the session shows it when it's done.
        # (Temporal turns a cancelled poll into its own error, not TimeoutError: so a
        # task and asyncio.wait, not wait_for.)
        waiting = asyncio.ensure_future(update.result())
        done, _ = await asyncio.wait({waiting}, timeout=self.sync_budget)
        if done:
            state = waiting.result()
        else:
            waiting.cancel()
            with contextlib.suppress(BaseException):
                await waiting
            raise TurnPending(
                {
                    "id": session_id,
                    "status": "thinking",
                    "status_url": f"/v1/builder/sessions/{session_id}",
                }
            ) from None
        return _view(await self._row(identity, session_id), state, self.registry.catalog)

    async def list(self, identity: Identity) -> list[dict[str, Any]]:
        require(identity, "publish")
        everyone = "owner" in identity.roles
        async with self.db.tenant(identity.tenant_id) as conn:
            rows = await conn.fetch(
                """SELECT * FROM builder_sessions WHERE tenant_id = app_tenant()
                     AND ($1 OR principal_id = $2) ORDER BY updated_at DESC LIMIT 100""",
                everyone,
                identity.principal_id,
            )
        return [_summary(r) for r in rows]

    async def publish(
        self, identity: Identity, session_id: str, confirmed: str | None = None
    ) -> dict[str, Any]:
        """The draft, as a new version, through the usual publishing (#138): the builder
        never publishes, and a draft that isn't safe to run is refused here like any.

        `confirmed` is the `grants_digest` the user was shown in the permission review:
        only they widen a draft (ADR 0013 §2, #164), so the grants must be exactly those."""
        from agent_worker.builder.guard import grants_digest
        from agent_worker.builder.workflow import BuilderSessionWorkflow

        from .registry import PublishRefused

        row = await self._row(identity, session_id)
        if row["status"] != "open":
            raise SessionClosed(f"this session is {row['status']}")
        handle = self.client.get_workflow_handle(session_id)
        state = await handle.query(BuilderSessionWorkflow.state)
        if not state.get("draft"):
            raise PublishRefused("there's no draft to publish yet: keep describing the agent")
        digest = grants_digest(state["draft"])
        if confirmed != digest:
            raise GrantsChanged(digest)
        published = await self.registry.publish(identity, state["draft"])
        async with self.db.tenant(identity.tenant_id) as conn:
            await conn.execute(
                """UPDATE builder_sessions SET status = 'published', published = $2,
                       updated_at = now() WHERE tenant_id = app_tenant() AND id = $1""",
                session_id,
                f"{published.agent_id}@{published.version}",
            )
        await handle.execute_update(BuilderSessionWorkflow.close)
        return {"session_id": session_id, **published.public()}

    async def close(self, identity: Identity, session_id: str) -> dict[str, Any]:
        from agent_worker.builder.workflow import BuilderSessionWorkflow

        row = await self._row(identity, session_id)
        if row["status"] == "open":
            handle = self.client.get_workflow_handle(session_id)
            if not await _ended(handle):
                await handle.execute_update(BuilderSessionWorkflow.close)
            await self._mark(identity, session_id, "closed")
        return {"id": session_id, "status": "closed" if row["status"] == "open" else row["status"]}

    async def _mark(self, identity: Identity, session_id: str, status: str) -> None:
        async with self.db.tenant(identity.tenant_id) as conn:
            await conn.execute(
                """UPDATE builder_sessions SET status = $2, updated_at = now()
                   WHERE tenant_id = app_tenant() AND id = $1""",
                session_id,
                status,
            )


async def _ended(handle: Any) -> bool:
    from temporalio.client import WorkflowExecutionStatus

    return (await handle.describe()).status != WorkflowExecutionStatus.RUNNING


def _summary(row: Any) -> dict[str, Any]:
    return {
        "id": row["id"],
        "title": row["title"],
        "status": row["status"],
        "turns": row["turns"],
        "cost_credits": str(row["cost_credits"]),
        "published": row["published"],
        "principal_id": row["principal_id"],
        "updated_at": row["updated_at"].isoformat(),
    }


def grants(draft: dict[str, Any] | None, catalog: Any) -> dict[str, Any] | None:
    """What the draft would be allowed to do, for the permission review the user confirms
    (ADR 0013 §2, §7; #168): each connector action with the catalog's own description,
    whether it writes, and who approves it; and its knowledge and memory access."""
    if not draft:
        return None
    permissions = draft.get("permissions") or {}
    connectors = draft.get("connectors") or {}
    versions = {
        use.get("connector_id"): use.get("version")
        for use in (connectors.values() if isinstance(connectors, dict) else ())
        if isinstance(use, dict)
    }
    approvals = {
        r.get("connector_action"): list(r.get("approver_roles") or ())
        for r in draft.get("approvals") or ()
        if isinstance(r, dict)
    }
    actions = []
    for granted in permissions.get("connector_actions") or ():
        connector_id, _, name = str(granted).partition(".")
        entry = catalog.get(connector_id, versions.get(connector_id)) if catalog else None
        action = entry.actions.get(name) if entry is not None else None
        actions.append(
            {
                "action": granted,
                "connector": entry.title if entry is not None else connector_id,
                "description": action.description if action is not None else None,
                "writes": bool(action.writes) if action is not None else None,
                "approved_by": approvals.get(granted, []),
            }
        )
    nodes = _all_nodes(draft)
    return {
        "actions": actions,
        # What leaves the platform without a connector (an emit), and who approves where:
        # a review that showed only connector actions said "nothing" for an agent that
        # sends a webhook event (#170).
        "emits": [
            {"step": n.get("id"), "destination": n.get("destination")}
            for n in nodes
            if n.get("type") == "emit"
        ],
        "approval_steps": [
            {"step": n.get("id"), "approver_roles": list(n.get("approver_roles") or ())}
            for n in nodes
            if n.get("type") == "approval"
        ],
        "side_effects": bool(permissions.get("side_effects")),
        "knowledge": permissions.get("knowledge", "none"),
        "memory": permissions.get("memory", "none"),
    }


def _all_nodes(draft: dict[str, Any]) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []

    def walk(nodes: Any) -> None:
        for node in nodes or ():
            if isinstance(node, dict):
                found.append(node)
                walk(node.get("body"))
                for branch in node.get("branches") or ():
                    walk(branch.get("nodes") if isinstance(branch, dict) else None)

    walk((draft.get("workflow") or {}).get("nodes"))
    return found


def _view(row: Any, state: dict[str, Any], catalog: Any = None) -> dict[str, Any]:
    from agent_worker.builder.guard import grants_digest

    keep = (
        "messages",
        "requirements",
        "questions",
        "draft",
        "results",
        "turns",
        "cost_credits",
        "budget_credits",
        "error",
        "history",
        "pending",
    )
    view = {**_summary(row), **{k: state.get(k) for k in keep}}
    view["grants"] = grants(state.get("draft"), catalog)
    view["grants_digest"] = grants_digest(state.get("draft"))  # what publishing confirms
    return view
