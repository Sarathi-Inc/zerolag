"""A builder session as a durable workflow (ADR 0013 §3, #162).

* `message` (an update) runs one turn: the pipeline's roles, as one activity, and
  returns the session's new state. Turns run one at a time.
* `state` (a query): the session as it stands.
* `close` (an update) ends it; so do seven idle days.

Everything a session holds lives in its workflow, so it survives restarts mid-turn.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from temporalio import activity, workflow
from temporalio.common import RetryPolicy

from .session import SESSION_BUDGET, SessionState  # plain data: safe in the workflow

IDLE = timedelta(days=7)


@dataclass
class SessionStart:
    tenant_id: str
    session_id: str
    principal_id: str
    rates: dict[str, Any] | None = None  # the rate card, pinned for the session
    budget_credits: float | None = None


@dataclass
class TurnRequest:
    start: SessionStart
    state: dict[str, Any]
    message: str


@workflow.defn(name="BuilderSession")
class BuilderSessionWorkflow:
    def __init__(self) -> None:
        self._state: dict[str, Any] = {}
        self._lock = asyncio.Lock()
        self._closed = False
        self._touched = False
        self._pending: str | None = None  # the message a turn is working on

    @workflow.run
    async def run(self, start: SessionStart) -> dict[str, Any]:
        self._state = SessionState(
            tenant_id=start.tenant_id,
            session_id=start.session_id,
            principal_id=start.principal_id,
            budget_credits=start.budget_credits or SESSION_BUDGET,
        ).as_dict()
        self._start = start
        while not self._closed:
            self._touched = False
            try:
                await workflow.wait_condition(lambda: self._closed or self._touched, timeout=IDLE)
            except TimeoutError:
                break  # seven idle days: the session ends; its index says so
        await workflow.wait_condition(lambda: not self._lock.locked())  # a turn in flight
        return self._state

    @workflow.update
    async def message(self, text: str) -> dict[str, Any]:
        async with self._lock:
            self._touched = True
            self._pending = text
            try:
                self._state = await workflow.execute_activity(
                    "builder.turn",
                    TurnRequest(self._start, self._state, text),
                    result_type=dict,
                    start_to_close_timeout=timedelta(minutes=15),  # several roles on a laptop
                    retry_policy=RetryPolicy(maximum_attempts=2),  # ledger holds are idempotent
                )
            finally:
                self._pending = None
            return self._state

    @message.validator
    def _validate_message(self, text: str) -> None:
        if self._closed:
            raise ValueError("this session is closed")
        if not isinstance(text, str) or not 0 < len(text.strip()) <= 8000:
            raise ValueError("a message is 1 to 8000 characters")

    @workflow.update
    async def close(self) -> dict[str, Any]:
        self._closed = True
        return self._state

    @workflow.query(name="state")
    def state(self) -> dict[str, Any]:
        """The session; while a turn runs, `pending` is the message it's working on, so a
        page that reloads mid-turn shows it and keeps waiting (#168)."""
        return {**self._state, "pending": self._pending}


class BuilderActivities:
    """The turn: the pipeline's roles, metered through the run machinery."""

    def __init__(
        self, agent_activities: Any, db: Any = None, pipeline: Any = None, catalog: Any = None
    ) -> None:
        self.agent_activities = agent_activities  # its models, ledger and provider limits
        self.db = db  # the session index
        self.pipeline = pipeline  # a fixed pipeline (tests); else the roles, per turn
        self.catalog = catalog  # the deployment's connector catalog

    async def _published(self, tenant_id: str) -> dict[str, str]:
        """The tenant's agents and their latest version: a draft can't reuse a version
        (published or retired, a version is the agent's for good)."""
        if self.db is None:
            return {}
        from .roles import later

        latest: dict[str, str] = {}
        async with self.db.tenant(tenant_id) as conn:
            rows = await conn.fetch(
                "SELECT agent_id, version FROM agents WHERE tenant_id = app_tenant()"
            )
        for row in rows:
            known = latest.get(row["agent_id"])
            if known is None or later(row["version"], known):
                latest[row["agent_id"]] = row["version"]
        return latest

    def _pipeline(self, start: SessionStart, published: dict[str, str] | None = None) -> Any:
        """The nine roles (#163), with the catalog and the session's pinned rate card;
        without a catalog, the intake alone."""
        if self.pipeline is not None:
            return self.pipeline
        if self.catalog is None:
            from .session import IntakePipeline

            return IntakePipeline()
        import os

        from .roles import BuilderPipeline

        attempts = int(os.environ.get("BUILDER_REPAIR_ATTEMPTS", "3"))
        return BuilderPipeline(
            self.catalog, start.rates, attempts=attempts, published=published or {}
        )

    @activity.defn(name="builder.turn")
    async def turn(self, req: TurnRequest) -> dict[str, Any]:
        from agent_engine.rates import RateCard

        from .session import BuilderModels, BuilderStopped, SessionState

        state = SessionState.from_dict(req.state)
        state.turns += 1
        state.error = None
        rates = RateCard.parse(req.start.rates) if req.start.rates else None
        models = BuilderModels(self.agent_activities, state, rates)
        try:
            published = await self._published(state.tenant_id)
            await self._pipeline(req.start, published).turn(state, req.message, models)
        except BuilderStopped as stopped:
            state.error = {"code": stopped.code, "message": str(stopped)}
            state.messages.append({"role": "builder", "content": str(stopped)})
        await self._index(state)
        return state.as_dict()

    async def _index(self, state: Any) -> None:
        if self.db is None:
            return
        goal = (state.requirements or {}).get("goal")
        async with self.db.tenant(state.tenant_id) as conn:
            await conn.execute(
                """UPDATE builder_sessions SET turns = $2, cost_credits = $3,
                       title = coalesce($4, title), updated_at = now()
                   WHERE tenant_id = app_tenant() AND id = $1""",
                state.session_id,
                state.turns,
                state.cost_credits,
                goal[:200] if goal else None,
            )

    def all(self) -> list[Any]:
        return [self.turn]
