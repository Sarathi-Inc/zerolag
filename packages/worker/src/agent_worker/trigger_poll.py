"""A Gmail trigger's poll (ADR 0018 §5, #242), on the tenant's run workers.

The triggers worker decides a poll is due and that its owner may still run the agent;
the poll itself runs here, where connection secrets and sandboxes are: the connector's
own vetted actions (`profile.get`, `history.list`, `messages.get`), with the agent's bound
Gmail connection, in a sandbox from the agent's package, as a run's connector steps are.

- No position yet (just turned on): the mailbox's current history ID, and no messages.
  A trigger starts from now; it doesn't backfill.
- From a position: the history since it, oldest first. New messages that carry every
  one of the trigger's labels are fetched, and kept if their sender and subject contain
  the trigger's text. The position moves to the last history record taken in full, so a
  burst bigger than one poll is taken by the next ones, never skipped.
- A position Gmail no longer keeps (`invalid_input`): start again from now, and say so.
"""

from __future__ import annotations

import contextlib
import re
from dataclasses import dataclass, field
from typing import Any

from agent_engine import ConnectorCall, NodeError
from agent_spec import CanonicalError

SNIPPET = 200


@dataclass
class PollRequest:
    tenant_id: str
    poll_id: str  # its sandbox's execution ID
    owner_id: str
    connector: str  # the spec's name for the Gmail connector
    connector_id: str
    connector_version: str
    connection_id: str
    package: str | None
    position: str | None
    labels: list[str] = field(default_factory=lambda: ["INBOX"])
    from_contains: str = ""
    subject_contains: str = ""
    max_messages: int = 20


@dataclass
class PollResult:
    position: str
    messages: list[dict[str, Any]] = field(default_factory=list)
    started: bool = False  # it had no position: from now on
    gap: bool = False  # its position was lost: from now on, and mail in between missed


class Poller:
    def __init__(self, connectors: Any, sandboxes: Any = None) -> None:
        self.connectors, self.sandboxes = connectors, sandboxes

    async def poll(self, req: PollRequest) -> PollResult:
        try:
            return await self._poll(req)
        finally:
            if self.sandboxes is not None and req.package:
                with contextlib.suppress(Exception):  # the launcher collects it anyway
                    await self.sandboxes.release(req.tenant_id, req.poll_id)

    async def _poll(self, req: PollRequest) -> PollResult:
        if not req.position:
            return PollResult(await self._now(req), started=True)
        try:
            page = await self._call(req, "history.list", {
                "start_history_id": req.position, "history_types": ["messageAdded"],
                "max_results": 100,
            }, 0)  # fmt: skip
        except NodeError as err:
            if err.code is CanonicalError.INVALID_INPUT:  # a position Gmail no longer keeps
                return PollResult(await self._now(req), gap=True)
            raise
        wanted = set(req.labels)
        candidates: list[str] = []
        labels_of: dict[str, list[str]] = {}
        position = req.position
        records = page.get("history") or []
        for record in records:
            for added in record.get("messagesAdded") or []:
                message = added.get("message") or {}
                ident = message.get("id")
                labels_of.setdefault(ident, list(message.get("labelIds") or []))
                if (
                    ident
                    and ident not in candidates
                    and wanted <= set(message.get("labelIds") or [])
                ):
                    candidates.append(ident)
            position = record.get("id") or position
            if len(candidates) >= req.max_messages:
                break
        else:  # every record taken: the mailbox's own latest position
            position = page.get("historyId") or position
        messages = []
        for n, ident in enumerate(candidates, start=1):
            found = await self._call(req, "messages.get", {"message_id": ident}, n)
            message = _message(found, ident, labels_of.get(ident, []))
            if _matches(message, req):
                messages.append(message)
        return PollResult(position, messages)

    async def _now(self, req: PollRequest) -> str:
        profile = await self._call(req, "profile.get", {}, 0)
        return str(profile["historyId"])

    async def _call(self, req: PollRequest, action: str, payload: dict[str, Any], n: int) -> Any:
        import asyncio
        import inspect

        call = ConnectorCall(
            execution_id=req.poll_id,
            node_id="trigger_poll",
            instance=f"{action}:{n}",
            connector=req.connector,
            action=action,
            input=payload,
            idempotency_key=f"{req.poll_id}:{action}:{n}",
            side_effects=False,
            attempt=1,
            tenant_id=req.tenant_id,
            principal_id=req.owner_id,
            connector_id=req.connector_id,
            connector_version=req.connector_version,
            connection_id=req.connection_id,
            package=req.package,
        )
        run = self.connectors.run
        result = (
            await run(call)
            if inspect.iscoroutinefunction(run)
            else await asyncio.to_thread(run, call)
        )
        return result.output


def _address(value: Any) -> str:
    """mailparser's `from` ({text, value: [{address, name}]}), or a plain string."""
    if isinstance(value, dict):
        return str(value.get("text") or ", ".join(
            v.get("address", "") for v in value.get("value") or []))  # fmt: skip
    return str(value or "")


def _message(found: dict[str, Any], ident: str, labels: list[str]) -> dict[str, Any]:
    """What a run gets: never the body or attachments (its own steps fetch those)."""
    text = re.sub(r"\s+", " ", str(found.get("text") or "")).strip()
    return {
        "id": ident,
        "thread_id": str(found.get("threadId") or found.get("thread_id") or ident),
        "from": _address(found.get("from")),
        "subject": str(found.get("subject") or ""),
        "date": str(found.get("date") or ""),
        "snippet": text[:SNIPPET],
        "labels": list(labels),
    }


def _matches(message: dict[str, Any], req: PollRequest) -> bool:
    return (req.from_contains.lower() in message["from"].lower()
            and req.subject_contains.lower() in message["subject"].lower())  # fmt: skip
