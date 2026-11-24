"""What agents remember about you, from the API (technical guide §12, ADR 0008, #219).

Memories are small facts and preferences an agent stored about a person. That person
sees all of them (pending ones too), confirms pending ones so agents may use them,
corrects them, and deletes them, one or all. Nobody else sees their content: an admin
sees only how many there are, by agent, category and status, to manage the tenant.
"""

from __future__ import annotations

from typing import Any

from .identity import Identity
from .registry import require

ADMIN_ROLES = ("owner", "admin")


class MemoryRefused(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status, self.code = status, code


def _shown(m: Any) -> dict[str, Any]:
    return {
        "id": m.id,
        "agent_id": m.agent_id,
        "category": m.category,
        "content": m.content,
        "source": m.source,  # agent, user or import
        "status": m.status,  # active, or pending_confirmation
        "confidence": m.confidence,
        "execution_id": m.execution_id,  # the run that wrote it
        "created_at": m.created_at.isoformat(),
        "updated_at": m.updated_at.isoformat(),
        "corrected_at": m.corrected_at.isoformat() if m.corrected_at else None,
        "expires_at": m.expires_at.isoformat(),
    }


class Memories:
    def __init__(self, db: Any) -> None:
        from platform_db.memory import MemoryStore

        self.db = db
        self.store = MemoryStore(db)

    async def mine(self, me: Identity, agent_id: str | None = None) -> list[dict[str, Any]]:
        require(me, "read_agents")
        found = await self.store.list_memories(
            me.tenant_id, principal_id=me.principal_id, agent_id=agent_id
        )
        return [_shown(m) for m in found]

    async def confirm(self, me: Identity, memory_id: str) -> dict[str, Any]:
        return await self._one(me, memory_id, self.store.confirm)

    async def correct(self, me: Identity, memory_id: str, content: str) -> dict[str, Any]:
        try:
            return await self._one(me, memory_id, self.store.correct, content=content)
        except ValueError as exc:  # empty, or too long: facts, not transcripts
            raise MemoryRefused(422, "invalid_input", str(exc)) from None

    async def delete(self, me: Identity, memory_id: str) -> None:
        await self._one(me, memory_id, self.store.delete)

    async def forget(self, me: Identity, agent_id: str | None = None) -> int:
        require(me, "read_agents")
        return await self.store.delete_all(
            me.tenant_id, principal_id=me.principal_id, agent_id=agent_id
        )

    async def summary(self, me: Identity) -> list[dict[str, Any]]:
        """For admins: how many memories there are, by agent, category and status. No
        content, and no one's ID: what people's memories say is theirs."""
        require(me, "memory_summary")
        async with self.db.tenant(me.tenant_id) as conn:
            rows = await conn.fetch(
                """SELECT agent_id, category, status, count(*) AS memories,
                          count(DISTINCT principal_id) AS people
                   FROM memories GROUP BY agent_id, category, status
                   ORDER BY agent_id, category, status"""
            )
        return [dict(r) for r in rows]

    async def _one(self, me: Identity, memory_id: str, step: Any, **kw: Any) -> Any:
        from platform_db.memory import MemoryNotFound

        require(me, "read_agents")
        try:
            done = await step(me.tenant_id, principal_id=me.principal_id, memory_id=memory_id, **kw)
        except MemoryNotFound:
            # Someone else's memory, or none: the same answer.
            raise MemoryRefused(404, "not_found", "no such memory") from None
        return _shown(done) if done is not None else None
