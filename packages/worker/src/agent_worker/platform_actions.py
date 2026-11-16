"""The built-in `platform` connector's actions: memory and knowledge (ADR 0008 §1, #81).

Agents call these through ordinary connector nodes. They run in the worker,
against the platform database, inside the run's tenant (ADR 0007):

* **Identity** (tenant, principal) comes from the run's trusted context, and
  the **policy** (agent ID, memory categories and retention, knowledge sources
  and `top_k`) from the spec. Both ride beside the call's data (`ConnectorCall`),
  which can only narrow them: a node can ask for fewer categories or results,
  never more.
* **`knowledge.search`** is permission-filtered twice (#80, acceptance #28),
  and limited to the spec's knowledge sources. Its results are data, with
  citations; they reach a model only through an input mapping.
* **`memory.write`** is exactly-once: the memory carries the call's operation ID.
"""

from __future__ import annotations

from typing import Any

from agent_engine import ConnectorCall, NodeError, StepResult
from agent_engine.operations import operation_id, request_hash
from agent_spec import CanonicalError
from platform_db.memory import CategoryNotAllowed, MemoryStore

from .knowledge.search import KnowledgeSearch


def _deny(message: str) -> NodeError:
    return NodeError(CanonicalError.NOT_AUTHORIZED, message)


def _invalid(message: str) -> NodeError:
    return NodeError(CanonicalError.INVALID_INPUT, message)


class PlatformActions:
    def __init__(
        self, *, memory: MemoryStore | None = None, search: KnowledgeSearch | None = None
    ) -> None:
        self.memory, self.search = memory, search

    async def run(self, call: ConnectorCall) -> StepResult:
        policy = call.platform
        if policy is None:
            raise _invalid("not a platform action")
        if not call.tenant_id or not call.principal_id:
            raise _deny("platform actions need the run's tenant and principal")
        handler = {
            "knowledge.search": self._knowledge_search,
            "memory.read": self._memory_read,
            "memory.write": self._memory_write,
        }.get(call.action)
        if handler is None:
            raise _invalid(f"unknown platform action '{call.action}'")
        return await handler(call, policy)

    # --- knowledge -----------------------------------------------------------------------

    async def _knowledge_search(self, call: ConnectorCall, policy: Any) -> StepResult:
        knowledge = policy.get("knowledge")
        if not knowledge or knowledge.get("access") != "read":
            raise _deny("this agent has no knowledge access")
        if self.search is None:
            raise NodeError(CanonicalError.CONNECTOR_ERROR, "knowledge search isn't available")
        query = call.input.get("query")
        if not isinstance(query, str) or not query.strip():
            raise _invalid("knowledge.search needs a query")
        top_k = min(int(call.input.get("top_k") or knowledge["top_k"]), knowledge["top_k"])
        result = await self.search.search(
            call.tenant_id,  # type: ignore[arg-type] - checked in run()
            principal_id=call.principal_id,  # type: ignore[arg-type]
            query=query,
            source_ids=knowledge["sources"],  # only the spec's sources, never others
            top_k=top_k,
        )
        return StepResult(
            {
                "results": [
                    {
                        "text": h.text,
                        "headings": list(h.heading_path),
                        "source_name": h.source_name,
                        "score": round(h.score, 6),
                        "citation": h.citation,
                    }
                    for h in result.hits
                ],
                "citations": result.citations,
                "keyword_only": result.keyword_only,
            }
        )

    # --- memory ------------------------------------------------------------------------------

    def _memory_policy(self, policy: Any, *, write: bool) -> dict[str, Any]:
        memory = policy.get("memory")
        allowed = ("read_write",) if write else ("read", "read_write")
        if not memory or memory.get("access") not in allowed:
            raise _deny(f"this agent may not {'write' if write else 'read'} memory")
        if self.memory is None:
            raise NodeError(CanonicalError.CONNECTOR_ERROR, "memory isn't available")
        return memory

    async def _memory_read(self, call: ConnectorCall, policy: Any) -> StepResult:
        memory = self._memory_policy(policy, write=False)
        asked = call.input.get("categories")
        categories = [c for c in (asked or memory["categories"]) if c in memory["categories"]]
        limit = min(
            int(call.input.get("limit") or memory["max_records_per_retrieval"]),
            memory["max_records_per_retrieval"],
        )
        found = await self.memory.read(  # type: ignore[union-attr]
            call.tenant_id,  # type: ignore[arg-type]
            principal_id=call.principal_id,  # type: ignore[arg-type]
            agent_id=policy["agent_id"],
            categories=categories,
            limit=limit,
        )
        return StepResult(
            {
                "memories": [
                    {
                        "id": m.id,
                        "category": m.category,
                        "content": m.content,
                        "source": m.source,
                        "confidence": m.confidence,
                        "created_at": m.created_at.isoformat(),
                    }
                    for m in found
                ]
            }
        )

    async def _memory_write(self, call: ConnectorCall, policy: Any) -> StepResult:
        memory = self._memory_policy(policy, write=True)
        req = request_hash(call.connector, call.action, call.input)
        try:
            stored = await self.memory.write(  # type: ignore[union-attr]
                call.tenant_id,  # type: ignore[arg-type]
                principal_id=call.principal_id,  # type: ignore[arg-type]
                agent_id=policy["agent_id"],
                category=str(call.input.get("category", "")),
                content=str(call.input.get("content", "")),
                allowed_categories=memory["categories"],
                retention_days=memory["retention_days"],
                source="agent",
                execution_id=call.execution_id,
                node_id=call.node_id,
                operation_id=operation_id(call.execution_id, call.instance, req),
                confidence=call.input.get("confidence"),
                needs_confirmation=bool(call.input.get("needs_confirmation", False)),
            )
        except CategoryNotAllowed as exc:
            raise _deny(str(exc)) from None
        except ValueError as exc:
            raise _invalid(str(exc)) from None
        return StepResult({"memory_id": stored.id, "status": stored.status})
