"""Conversations with chat agents (ADR 0020, #250).

- **Each message is one run** of the conversation's agent version, given the history:
  the earlier messages, decrypted here, trimmed to the spec's window (newest first,
  within both limits), carried in the run's encrypted payload. It's untrusted data.
- **One message at a time:** the conversation's lock is taken before the run is
  recorded or started (`before_admit`); while a run answers, another message is
  `ConversationBusy`.
- **Transcripts are encrypted** here, before the store sees them: a data key per
  message, bound to tenant, conversation and sequence. Logs carry IDs and sizes only.
- **Only the owner** reads, sends to, or deletes a conversation. Anyone else: as if it
  weren't there. Owners and admins get counts (`summary`).
- **Replies are recorded when the run ends:** at once if it ends within the request,
  else the next time the conversation is read or written (`_settle`).
"""

from __future__ import annotations

import logging
from datetime import UTC
from typing import Any

from .identity import Identity
from .registry import require

log = logging.getLogger(__name__)

CHANNELS = ("ui", "api", "a2a", "mcp")


class ConversationNotFound(Exception):
    pass


class NotAChatAgent(Exception):
    pass


def _aad(tenant_id: str, conversation_id: str, seq: int) -> bytes:
    return f"agent-builder/conversation/v1:{tenant_id}:{conversation_id}:{seq}".encode()


def window(messages: list[dict[str, Any]], max_messages: int, max_characters: int) -> list:
    """The newest messages that fit both limits, oldest first (ADR 0020 §1)."""
    kept: list[dict[str, Any]] = []
    size = 0
    for message in reversed(messages):
        if len(kept) >= max_messages or size + len(message["text"]) > max_characters:
            break
        kept.append(message)
        size += len(message["text"])
    return list(reversed(kept))


class Conversations:
    def __init__(self, store: Any, runs: Any, keys: Any = None) -> None:
        self.store, self.runs, self.keys = store, runs, keys

    # --- the person's own ------------------------------------------------------------------

    async def start(
        self,
        identity: Identity,
        agent_id: str,
        *,
        channel: str = "api",
        context_id: str | None = None,
        version: str | None = None,
    ) -> dict[str, Any]:
        """A new conversation (or, with an A2A context ID this caller used before, that
        one). The agent must be a chat agent; the conversation keeps its version."""
        from agent_spec import parse_spec

        require(identity, "run", agent_id=agent_id)
        if context_id is not None:
            found = await self.store.by_context(identity.tenant_id, identity.principal_id,
                                                agent_id, context_id)  # fmt: skip
            if found is not None:
                return found.public()
        version = await self.runs.registry.choose(identity, agent_id, version=version)
        agent = await self.runs.registry.get(identity, agent_id, version)
        if parse_spec(agent.spec).chat is None:
            raise NotAChatAgent(f"{agent_id} isn't a chat agent (its spec has no `chat`)")
        made = await self.store.create(
            identity.tenant_id, agent_id=agent_id, agent_version=agent.version,
            owner_id=identity.principal_id, channel=channel if channel in CHANNELS else "api",
            context_id=context_id,
        )  # fmt: skip
        log.info("conversation %s started with %s@%s (%s)", made.id, agent_id, agent.version,
                 made.channel)  # fmt: skip
        return made.public()

    async def send(
        self, identity: Identity, conversation_id: str, message: str, *, wait: float | None = None
    ) -> dict[str, Any]:
        """One message: one run, given the history. Returns the run as `Runs.create` does
        (raising `Started` when it didn't end in time); its reply is recorded when it ends."""
        from agent_spec import parse_spec
        from agent_worker.files import seal

        from .runs import Started

        conversation = await self._own(identity, conversation_id)
        conversation = await self._settle(identity, conversation)
        agent = await self.runs.registry.get(identity, conversation.agent_id,
                                             conversation.agent_version)  # fmt: skip
        history_policy = parse_spec(agent.spec).chat.history
        earlier = window(await self._history(identity.tenant_id, conversation),
                         history_policy.max_messages, history_policy.max_characters)  # fmt: skip
        seq = await self.store.next_seq(identity.tenant_id, conversation.id)
        sealed = await seal(message.encode(), self.keys,
                            _aad(identity.tenant_id, conversation.id, seq))  # fmt: skip

        async def lock(run_id: str) -> None:  # before the run is recorded or started
            await self.store.begin(identity.tenant_id, conversation.id, seq=seq, sealed=sealed,
                                   characters=len(message), run_id=run_id)  # fmt: skip
            started.append(run_id)

        started: list[str] = []
        try:
            run = await self.runs.create(
                identity, conversation.agent_id, {"message": message},
                version=conversation.agent_version,
                idempotency_key=f"{conversation.id}:{seq}",
                channel={"ui": "rest", "api": "rest"}.get(conversation.channel,
                                                          conversation.channel),
                context_id=conversation.context_id,
                conversation={"id": conversation.id, "history": earlier},
                before_admit=lock,
                wait=wait,
            )  # fmt: skip
        except Started:
            raise  # it's answering: the reply is recorded when it ends
        except Exception:
            if started:  # admitted the message, then the run couldn't start: not answered
                await self.store.finish(identity.tenant_id, conversation.id,
                                        run_id=started[0], sealed=None)  # fmt: skip
            raise
        log.info("conversation %s: message %d (%d characters), run %s", conversation.id, seq,
                 len(message), run["id"])  # fmt: skip
        await self._settle(identity, await self.store.get(identity.tenant_id, conversation.id))
        return run | {"conversation": conversation.id}

    async def get(self, identity: Identity, conversation_id: str) -> dict[str, Any]:
        conversation = await self._settle(identity, await self._own(identity, conversation_id))
        return conversation.public() | {
            "messages": await self._history(identity.tenant_id, conversation, every=True)
        }

    async def list(self, identity: Identity) -> list[dict[str, Any]]:
        require(identity, "run")
        rows = await self.store.of_owner(identity.tenant_id, identity.principal_id)
        return [r.public() for r in rows]

    async def summary(self, identity: Identity) -> dict[str, int]:
        """Owners and admins: how many conversations, never what they say."""
        require(identity, "conversation_summary")
        return await self.store.summary(identity.tenant_id)

    async def delete(self, identity: Identity, conversation_id: str) -> None:
        conversation = await self._own(identity, conversation_id)
        await self.store.delete(identity.tenant_id, conversation.id)
        log.info("conversation %s deleted by its owner", conversation.id)

    # --- inside ---------------------------------------------------------------------------

    async def _own(self, identity: Identity, conversation_id: str) -> Any:
        require(identity, "run")
        found = await self.store.get(identity.tenant_id, conversation_id)
        if found is None or found.owner_id != identity.principal_id:
            raise ConversationNotFound(conversation_id)
        require(identity, "run", agent_id=found.agent_id)  # a key limited to some agents
        return found

    async def _history(
        self, tenant_id: str, conversation: Any, *, every: bool = False
    ) -> list[dict[str, Any]]:
        """The messages, decrypted: for the next run, those answered or replied (an
        unanswered message is kept, marked, and shown to the owner, not to the model)."""
        from agent_worker.files import unseal

        out = []
        for m in await self.store.messages(tenant_id, conversation.id):
            if not every and m.state == "pending":
                continue
            text = (await unseal(m.sealed, self.keys, _aad(tenant_id, conversation.id, m.seq))
                    ).decode()  # fmt: skip
            item = {"role": m.role, "text": text,
                    "at": m.at.astimezone(UTC).isoformat().replace("+00:00", "Z")}  # fmt: skip
            if every:
                item |= {"seq": m.seq, "state": m.state, "run_id": m.run_id}
            out.append(item)
        return out

    async def _settle(self, identity: Identity, conversation: Any) -> Any:
        """If its run has ended, record the reply (or that there's none) and free it."""
        from agent_worker.files import seal

        from .runs import NotFinished

        if conversation is None or conversation.run_id is None:
            return conversation
        run_id = conversation.run_id
        try:
            result = await self.runs.result(identity, run_id)
        except NotFinished:
            return conversation  # still answering, or waiting for an approval
        reply = (result.get("output") or {}).get("reply") if result["status"] == "succeeded" \
            else None  # fmt: skip
        sealed = None
        if isinstance(reply, str):
            seq = await self.store.next_seq(identity.tenant_id, conversation.id)
            sealed = await seal(reply.encode(), self.keys,
                                _aad(identity.tenant_id, conversation.id, seq))  # fmt: skip
        await self.store.finish(identity.tenant_id, conversation.id, run_id=run_id,
                                sealed=sealed, characters=len(reply or ""))  # fmt: skip
        return await self.store.get(identity.tenant_id, conversation.id)
