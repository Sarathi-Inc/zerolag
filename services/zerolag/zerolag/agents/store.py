"""Native agents' run history, conversations and users, in Zerolag's Postgres.

A `Store` is bound to one `AgentScope`: every query is filtered by it and every insert is
stamped with it, so a Try or check run can never show up in the deployed agent's history.
The schema belongs to Alembic.
"""

import json
import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from zerolag.agents.models import (
    NativeConversation,
    NativeFeedback,
    NativeMemory,
    NativeRun,
)
from zerolag.agents.scope import AgentScope
from zerolag.agents.version import RUNTIME_VERSION

log = logging.getLogger("zerolag.agents.runs")

MAX_INPUT_CHARS = 100_000
MAX_ID_CHARS = 200
MAX_LISTED_INPUT = 512  # characters of a tool call's input in the run list
MAX_PAGE = 100
MAX_HISTORY_TURNS = 40  # earlier turns sent with each message
UNEXPECTED = "Something went wrong running the agent."


class ConversationNotFound(LookupError):
    pass


class InvalidInput(ValueError):
    """The input can't be run. The message is safe to show the caller."""


def check_input(text: str) -> None:
    if len(text) > MAX_INPUT_CHARS:
        raise InvalidInput(f"The input is too long (max {MAX_INPUT_CHARS:,} characters).")
    if not text.strip():
        raise InvalidInput("The input is empty.")


class AllUsers:
    """Marks a read across every user's runs (the key holder's `?allUsers=true`)."""


ALL_USERS = AllUsers()
UserFilter = str | None | AllUsers


def new_run_id() -> str:
    return f"run_{uuid.uuid4().hex}"


def short_input(value: Any, limit: int) -> Any:
    """`value` when its JSON fits in `limit` characters, else its JSON cut to fit, ending '…'."""
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return value if len(text) <= limit else text[: limit - 1] + "…"


def run_dict(run: NativeRun, listed: bool = False) -> dict[str, Any]:
    """The run as the API returns it; `listed` (the run list) shortens tool inputs."""
    calls = json.loads(run.tool_calls_json) if run.tool_calls_json else []
    if listed:
        calls = [{**c, "input": short_input(c.get("input"), MAX_LISTED_INPUT)} for c in calls]
    return {
        "id": run.id,
        "created_at": run.created_at.isoformat(),
        "status": run.status,
        "input": json.loads(run.input_json),
        "output": run.output,
        "model": run.model,
        "input_tokens": run.input_tokens or 0,
        "output_tokens": run.output_tokens or 0,
        "latency_ms": run.latency_ms or 0,
        "error": run.error,
        "conversation_id": run.conversation_id,
        "tool_calls": calls,
    }


def log_line(run: NativeRun, truncated: bool = False) -> str:
    """One structured line per run, with OpenTelemetry semantic-convention field names."""
    calls = json.loads(run.tool_calls_json) if run.tool_calls_json else []
    return json.dumps(
        {
            "event": "run",
            "run.id": run.id,
            "run.status": run.status,
            "run.truncated": truncated,
            "gen_ai.request.model": run.model,
            "gen_ai.usage.input_tokens": run.input_tokens,
            "gen_ai.usage.output_tokens": run.output_tokens,
            "duration_ms": run.latency_ms,
            "conversation.id": run.conversation_id,
            "run.tool_calls": len(calls),
            "error.message": run.error,
            "project.id": run.project_id,
            "run.env": run.env,
        }
    )


class Store:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        scope: AgentScope,
        build_id: str | None = None,
    ) -> None:
        self.sessions = sessions
        self.scope = scope
        self.build_id = build_id

    def _in_scope(self, model: Any) -> list[Any]:
        return [
            model.project_id == self.scope.project_id,
            model.env == self.scope.env,
            model.session == self.scope.session,
        ]

    async def get(self, run_id: str, user_id: UserFilter) -> NativeRun | None:
        """A run of another user (no user is a user too) counts as missing. `ALL_USERS`
        (the key holder's `?allUsers=true`) reads any user's run."""
        async with self.sessions() as s:
            run = (
                await s.execute(
                    select(NativeRun).where(*self._in_scope(NativeRun), NativeRun.id == run_id)
                )
            ).scalar_one_or_none()
        return run if run is not None and (user_id is ALL_USERS or run.user_id == user_id) else None

    async def page(
        self, limit: int, cursor: int | None, user_id: UserFilter
    ) -> tuple[list[NativeRun], int | None]:
        """This user's runs, newest first (at most `MAX_PAGE`). The cursor is the `seq` of the
        last run on the previous page."""
        limit = max(1, min(limit, MAX_PAGE))
        query = (
            select(NativeRun)
            .where(*self._in_scope(NativeRun))
            .order_by(NativeRun.seq.desc())
            .limit(limit + 1)
        )
        if user_id is not ALL_USERS:
            query = query.where(
                NativeRun.user_id.is_(None) if user_id is None else NativeRun.user_id == user_id
            )
        if cursor is not None:
            query = query.where(NativeRun.seq < cursor)
        async with self.sessions() as s:
            rows = list((await s.execute(query)).scalars())
        more = len(rows) > limit
        rows = rows[:limit]
        return rows, (rows[-1].seq if more else None)

    async def record(
        self,
        *,
        model: str | None,
        input: Any,
        output: str | None,
        input_tokens: int,
        output_tokens: int,
        error: str | None,
        conversation_id: str | None,
        user_id: str | None,
        latency_ms: int,
        run_id: str | None = None,
        tool_calls: list[dict[str, Any]] | None = None,
        truncated: bool = False,
    ) -> NativeRun:
        """Store one run and log its line; `truncated` (the reply hit the token limit) is
        only logged."""
        run = NativeRun(
            **self.scope_values(),
            id=run_id or new_run_id(),
            created_at=datetime.now(UTC),
            status="failed" if error else "succeeded",
            input_json=json.dumps(input, ensure_ascii=False),
            output=output,
            model=model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            latency_ms=latency_ms,
            error=error,
            conversation_id=conversation_id,
            user_id=user_id,
            tool_calls_json=json.dumps(tool_calls or [], ensure_ascii=False),
            build_id=self.build_id,
            runtime_version=RUNTIME_VERSION,
        )
        async with self.sessions() as s:
            s.add(run)
            await s.commit()
        log.info(log_line(run, truncated))
        return run

    def scope_values(self) -> dict[str, str]:
        return {
            "project_id": self.scope.project_id,
            "env": self.scope.env,
            "session": self.scope.session,
        }

    async def new_conversation(
        self, user_id: str | None, conversation_id: str | None = None
    ) -> NativeConversation:
        conv = NativeConversation(
            **self.scope_values(),
            id=conversation_id or f"conv_{uuid.uuid4().hex}",
            created_at=datetime.now(UTC),
            user_id=user_id,
        )
        async with self.sessions() as s:
            s.add(conv)
            await s.commit()
        return conv

    async def conversation_for_context(self, context_id: str, user_id: str | None) -> str:
        """An A2A context is a conversation: create it on first use."""
        if len(context_id) > MAX_ID_CHARS:
            raise InvalidInput(f"A context id has at most {MAX_ID_CHARS} characters.")
        async with self.sessions() as s:
            existing = await self._conversation(s, context_id)
            if existing is not None:
                if existing.user_id != user_id:
                    raise ConversationNotFound(context_id)
                return context_id
        try:
            await self.new_conversation(user_id, context_id)
        except IntegrityError:
            pass  # created concurrently
        return context_id

    async def _conversation(
        self, s: AsyncSession, conversation_id: str
    ) -> NativeConversation | None:
        return (
            await s.execute(
                select(NativeConversation).where(
                    *self._in_scope(NativeConversation), NativeConversation.id == conversation_id
                )
            )
        ).scalar_one_or_none()

    async def history(self, conversation_id: str, user_id: str | None) -> list[dict[str, Any]]:
        """The (at most 40) latest successful turns of a conversation, oldest first."""
        async with self.sessions() as s:
            conv = await self._conversation(s, conversation_id)
            if conv is None or conv.user_id != user_id:
                raise ConversationNotFound(conversation_id)
            turns = (
                await s.execute(
                    select(NativeRun)
                    .where(
                        *self._in_scope(NativeRun),
                        NativeRun.conversation_id == conversation_id,
                        NativeRun.status == "succeeded",
                    )
                    .order_by(NativeRun.seq.desc())
                    .limit(MAX_HISTORY_TURNS)
                )
            ).scalars()
        messages: list[dict[str, Any]] = []
        for turn in reversed(list(turns)):
            messages.append({"role": "user", "content": json.loads(turn.input_json)})
            messages.append({"role": "assistant", "content": turn.output})
        return messages

    async def delete_user(self, user_id: str) -> int:
        """Erase one user's data in this scope; returns the rows deleted."""
        count = 0
        async with self.sessions() as s:
            for model in (NativeRun, NativeConversation, NativeMemory, NativeFeedback):
                result = await s.execute(
                    delete(model).where(*self._in_scope(model), model.user_id == user_id)
                )
                count += result.rowcount
            await s.commit()
        return count


async def delete_scope(sessions: async_sessionmaker[AsyncSession], scope: AgentScope) -> None:
    """Remove every row of a preview or check scope. The deployed scope is never removed
    this way."""
    if scope.env == "deployed":
        raise ValueError("The deployed agent's data is never deleted as a scope.")
    async with sessions() as s:
        for model in (NativeRun, NativeConversation, NativeMemory, NativeFeedback):
            await s.execute(
                delete(model).where(
                    model.project_id == scope.project_id,
                    model.env == scope.env,
                    model.session == scope.session,
                )
            )
        await s.commit()


async def delete_env(sessions: async_sessionmaker[AsyncSession], env: str) -> None:
    """Remove every row of every scope in a `preview` or `check` environment (on startup: no
    Try session or check survives a restart)."""
    if env == "deployed":
        raise ValueError("The deployed agent's data is never deleted as a scope.")
    async with sessions() as s:
        for model in (NativeRun, NativeConversation, NativeMemory, NativeFeedback):
            await s.execute(delete(model).where(model.env == env))
        await s.commit()
