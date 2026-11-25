"""Conversations and their messages (ADR 0020 §3-4, #250).

Rows only: a message's text arrives here already sealed (encrypted by the gateway, bound
to tenant, conversation and sequence), and leaves sealed. This module never sees a
transcript in the clear.

One message at a time: `begin` takes the conversation's row lock and refuses while a run
is answering (`ConversationBusy`). The run's ID is known before it starts (from the
message's idempotency key), so the conversation names it from the first moment.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

DEFAULT_RETENTION_DAYS = 30


class ConversationBusy(Exception):
    def __init__(self, run_id: str) -> None:
        super().__init__(f"the conversation is answering a message (run {run_id})")
        self.run_id = run_id


@dataclass(frozen=True)
class Conversation:
    tenant_id: str
    id: str
    agent_id: str
    agent_version: str
    owner_id: str
    channel: str
    context_id: str | None
    run_id: str | None
    messages: int
    characters: int
    created_at: datetime
    last_message_at: datetime | None
    expires_at: datetime

    def public(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "agent_id": self.agent_id,
            "agent_version": self.agent_version,
            "channel": self.channel,
            "context_id": self.context_id,
            "answering": self.run_id,
            "messages": self.messages,
            "created_at": self.created_at.isoformat(),
            "last_message_at": self.last_message_at.isoformat() if self.last_message_at else None,
            "expires_at": self.expires_at.isoformat(),
        }


@dataclass(frozen=True)
class Message:
    seq: int
    role: str
    sealed: bytes
    characters: int
    run_id: str | None
    state: str
    at: datetime


def new_id() -> str:
    return f"cnv_{uuid.uuid4().hex}"


def _conversation(row: Any) -> Conversation:
    return Conversation(
        tenant_id=str(row["tenant_id"]), id=row["id"], agent_id=row["agent_id"],
        agent_version=row["agent_version"], owner_id=row["owner_id"], channel=row["channel"],
        context_id=row["context_id"], run_id=row["run_id"], messages=row["messages"],
        characters=row["characters"], created_at=row["created_at"],
        last_message_at=row["last_message_at"], expires_at=row["expires_at"],
    )  # fmt: skip


def _message(row: Any) -> Message:
    return Message(row["seq"], row["role"], bytes(row["sealed"]), row["characters"],
                   row["run_id"], row["state"], row["at"])  # fmt: skip


class ConversationStore:
    def __init__(self, db: Any) -> None:
        self.db = db

    async def retention_days(self, conn: Any) -> int:
        days = await conn.fetchval(
            "SELECT conversation_retention_days FROM tenant_limits WHERE tenant_id = app_tenant()"
        )
        return days or DEFAULT_RETENTION_DAYS

    async def create(
        self,
        tenant_id: str,
        *,
        agent_id: str,
        agent_version: str,
        owner_id: str,
        channel: str,
        context_id: str | None = None,
    ) -> Conversation:
        """A new conversation; with a context ID already used by this caller and agent,
        that conversation (A2A: the same context is the same conversation)."""
        async with self.db.tenant(tenant_id) as conn:
            days = await self.retention_days(conn)
            row = await conn.fetchrow(
                """INSERT INTO conversations (tenant_id, id, agent_id, agent_version, owner_id,
                       channel, context_id, expires_at)
                   VALUES (app_tenant(), $1, $2, $3, $4, $5, $6, $7)
                   ON CONFLICT (tenant_id, owner_id, agent_id, context_id)
                       WHERE context_id IS NOT NULL DO NOTHING
                   RETURNING *""",
                new_id(), agent_id, agent_version, owner_id, channel, context_id,
                datetime.now(UTC) + timedelta(days=days),
            )  # fmt: skip
            if row is None:  # the context's conversation exists
                row = await conn.fetchrow(
                    """SELECT * FROM conversations WHERE tenant_id = app_tenant()
                         AND owner_id = $1 AND agent_id = $2 AND context_id = $3""",
                    owner_id, agent_id, context_id,
                )  # fmt: skip
        return _conversation(row)

    async def get(self, tenant_id: str, conversation_id: str) -> Conversation | None:
        async with self.db.tenant(tenant_id) as conn:
            row = await conn.fetchrow(
                "SELECT * FROM conversations WHERE tenant_id = app_tenant() AND id = $1",
                conversation_id,
            )
        return None if row is None else _conversation(row)

    async def by_context(
        self, tenant_id: str, owner_id: str, agent_id: str, context_id: str
    ) -> Conversation | None:
        async with self.db.tenant(tenant_id) as conn:
            row = await conn.fetchrow(
                """SELECT * FROM conversations WHERE tenant_id = app_tenant()
                     AND owner_id = $1 AND agent_id = $2 AND context_id = $3""",
                owner_id, agent_id, context_id,
            )  # fmt: skip
        return None if row is None else _conversation(row)

    async def of_owner(self, tenant_id: str, owner_id: str, limit: int = 100) -> list[Conversation]:
        async with self.db.tenant(tenant_id) as conn:
            rows = await conn.fetch(
                """SELECT * FROM conversations WHERE tenant_id = app_tenant() AND owner_id = $1
                   ORDER BY coalesce(last_message_at, created_at) DESC LIMIT $2""",
                owner_id, limit,
            )  # fmt: skip
        return [_conversation(r) for r in rows]

    async def summary(self, tenant_id: str) -> dict[str, int]:
        """For owners and admins: how many, never what they say (ADR 0020 §3)."""
        async with self.db.tenant(tenant_id) as conn:
            row = await conn.fetchrow(
                """SELECT count(*) AS conversations, coalesce(sum(messages), 0) AS messages,
                          coalesce(sum(characters), 0) AS characters
                   FROM conversations WHERE tenant_id = app_tenant()"""
            )
        return {k: int(row[k]) for k in ("conversations", "messages", "characters")}

    async def messages(self, tenant_id: str, conversation_id: str) -> list[Message]:
        async with self.db.tenant(tenant_id) as conn:
            rows = await conn.fetch(
                """SELECT * FROM conversation_messages WHERE tenant_id = app_tenant()
                     AND conversation_id = $1 ORDER BY seq""",
                conversation_id,
            )
        return [_message(r) for r in rows]

    async def next_seq(self, tenant_id: str, conversation_id: str) -> int:
        async with self.db.tenant(tenant_id) as conn:
            return 1 + await conn.fetchval(
                """SELECT coalesce(max(seq), 0) FROM conversation_messages
                   WHERE tenant_id = app_tenant() AND conversation_id = $1""",
                conversation_id,
            )

    async def begin(
        self, tenant_id: str, conversation_id: str, *, seq: int, sealed: bytes,
        characters: int, run_id: str,
    ) -> None:  # fmt: skip
        """The person's message, and the run answering it. Refused while another runs."""
        async with self.db.tenant(tenant_id) as conn:
            row = await conn.fetchrow(
                """SELECT run_id FROM conversations WHERE tenant_id = app_tenant() AND id = $1
                   FOR UPDATE""",
                conversation_id,
            )
            if row is None:
                raise LookupError(conversation_id)
            if row["run_id"] is not None:
                raise ConversationBusy(row["run_id"])
            await conn.execute(
                """INSERT INTO conversation_messages (tenant_id, conversation_id, seq, role,
                       sealed, characters, run_id, state)
                   VALUES (app_tenant(), $1, $2, 'user', $3, $4, $5, 'pending')""",
                conversation_id, seq, sealed, characters, run_id,
            )  # fmt: skip
            await self._touch(conn, conversation_id, run_id=run_id, characters=characters)

    async def finish(
        self, tenant_id: str, conversation_id: str, *, run_id: str, sealed: bytes | None,
        characters: int = 0,
    ) -> bool:  # fmt: skip
        """The run answering `run_id` ended: its reply (`sealed`), or none if it failed or
        was cancelled (the message stays, unanswered). False if it was already settled."""
        async with self.db.tenant(tenant_id) as conn:
            row = await conn.fetchrow(
                """SELECT run_id FROM conversations WHERE tenant_id = app_tenant() AND id = $1
                   FOR UPDATE""",
                conversation_id,
            )
            if row is None or row["run_id"] != run_id:
                return False
            seq = await conn.fetchval(
                """UPDATE conversation_messages SET state = $3 WHERE tenant_id = app_tenant()
                     AND conversation_id = $1 AND run_id = $2 AND role = 'user'
                   RETURNING seq""",
                conversation_id, run_id, "answered" if sealed is not None else "unanswered",
            )  # fmt: skip
            if sealed is not None:
                await conn.execute(
                    """INSERT INTO conversation_messages (tenant_id, conversation_id, seq,
                           role, sealed, characters, run_id)
                       VALUES (app_tenant(), $1, $2, 'agent', $3, $4, $5)""",
                    conversation_id, (seq or 0) + 1, sealed, characters, run_id,
                )  # fmt: skip
            await self._touch(conn, conversation_id, run_id=None, characters=characters,
                              replied=sealed is not None)  # fmt: skip
        return True

    async def _touch(
        self, conn: Any, conversation_id: str, *, run_id: str | None, characters: int,
        replied: bool = False,
    ) -> None:  # fmt: skip
        days = await self.retention_days(conn)
        await conn.execute(
            """UPDATE conversations SET run_id = $2, characters = characters + $3,
                   messages = messages + (CASE WHEN $2::text IS NOT NULL OR $5 THEN 1 ELSE 0 END),
                   last_message_at = now(), expires_at = now() + make_interval(days => $4)
               WHERE tenant_id = app_tenant() AND id = $1""",
            conversation_id, run_id, characters, days, replied,
        )  # fmt: skip

    async def delete(self, tenant_id: str, conversation_id: str) -> bool:
        async with self.db.tenant(tenant_id) as conn:
            done = await conn.execute(
                "DELETE FROM conversations WHERE tenant_id = app_tenant() AND id = $1",
                conversation_id,
            )
        return done.endswith(" 1")
