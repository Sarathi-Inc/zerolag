"""The triggers worker (ADR 0018 §3, #241): `agent-triggers`.

It runs `TriggerFiring`, the short workflow each trigger's schedule starts, on the
`triggers` queue. A firing:
1. rechecks the trigger and its owner: still on; the owner's authorization not lapsed;
   still a member; the agent's connections still usable;
2. admits the run as the owner through the gateway's own `Runs.create`, so every check a
   run started by hand gets, it gets (release, bindings, credit, plan, active runs), with
   the idempotency key `trigger:{agent}/{name}:{scheduled time}`: a retried or replayed
   firing joins the same run;
3. waits for the run to end, so a schedule's overlap policy applies to runs, and records
   the outcome. Three failures in a row (refused, or the run failed) pause the trigger.

It lives in the gateway's package, so admission isn't duplicated; it runs as its own
process, scaled on the `triggers` queue's backlog (to zero between firings).

Environment: the gateway's (AGENT_BUILDER_DATABASE_URL, TEMPORAL_*, S3_ENDPOINT,
OPENBAO_*, GATEWAY_CATALOG, ...), and TRIGGERS_AUTHORIZATION_DAYS.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from temporalio import activity, workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError

with workflow.unsafe.imports_passed_through():
    from agent_worker.trigger_poll import PollRequest, PollResult

    from .triggers import TRIGGERS_QUEUE, WORKFLOW, FiringRef

log = logging.getLogger("agent_gateway.trigger_worker")

TERMINAL = ("succeeded", "failed", "cancelled")


@dataclass
class Fire:
    ref: FiringRef
    scheduled_at: str  # ISO 8601, UTC
    message: dict[str, Any] | None = None  # a Gmail trigger's new message (#242)


@dataclass
class Prepared:
    """What kind of firing this is, and, for a poll, what to ask the run workers."""

    kind: str
    refused: str | None = None
    queue: str | None = None
    poll: PollRequest | None = None


@dataclass
class Polled:
    ref: FiringRef
    scheduled_at: str
    result: PollResult | None = None
    failure: str | None = None


@dataclass
class Fired:
    outcome: str  # started | refused | skipped
    firing_key: str
    run_id: str | None = None
    reason: str | None = None


@dataclass
class Ended:
    ref: FiringRef
    firing_key: str
    scheduled_at: str
    run_id: str
    status: str
    reason: str | None


@workflow.defn(name=WORKFLOW)
class TriggerFiringWorkflow:
    @workflow.run
    async def run(self, ref: FiringRef) -> dict[str, Any]:
        scheduled = _scheduled_time()
        prepared: Prepared = await workflow.execute_activity(
            "trigger.prepare",
            Fire(ref, scheduled.isoformat()),
            result_type=Prepared,
            start_to_close_timeout=timedelta(minutes=1),
            retry_policy=RetryPolicy(maximum_attempts=5),
        )
        if prepared.kind == "gmail":
            return await self._poll(ref, scheduled, prepared)
        fired: Fired = await workflow.execute_activity(
            "trigger.fire",
            Fire(ref, scheduled.isoformat()),
            result_type=Fired,
            start_to_close_timeout=timedelta(minutes=2),
            retry_policy=RetryPolicy(maximum_attempts=5),  # idempotent: the run's key
        )
        if fired.outcome != "started" or fired.run_id is None:
            return {"outcome": fired.outcome, "reason": fired.reason}
        began = workflow.now()
        while True:
            status, reason = await workflow.execute_activity(
                "trigger.run_status",
                args=[ref.tenant_id, fired.run_id],
                result_type=list,
                start_to_close_timeout=timedelta(seconds=30),
                retry_policy=RetryPolicy(maximum_attempts=10),
            )
            if status in TERMINAL:
                break
            await workflow.sleep(check_every((workflow.now() - began).total_seconds()))
        await workflow.execute_activity(
            "trigger.ended",
            Ended(ref, fired.firing_key, scheduled.isoformat(), fired.run_id, status, reason),
            start_to_close_timeout=timedelta(minutes=1),
            retry_policy=RetryPolicy(maximum_attempts=10),
        )
        return {"outcome": status, "run_id": fired.run_id}

    async def _poll(
        self, ref: FiringRef, scheduled: datetime, prepared: Prepared
    ) -> dict[str, Any]:
        """A Gmail trigger (#242): poll on the run workers, then one run per new message.
        It doesn't wait for them (a run waiting days for an approval mustn't stop the
        inbox being read): the next poll records how they went."""
        if prepared.refused or prepared.poll is None:
            return {"outcome": "refused", "reason": prepared.refused}
        try:
            result: PollResult = await workflow.execute_activity(
                "agent.trigger_poll",
                prepared.poll,
                result_type=PollResult,
                task_queue=prepared.queue,
                start_to_close_timeout=timedelta(minutes=5),
                retry_policy=RetryPolicy(maximum_attempts=3),
            )
        except ActivityError as exc:
            cause = getattr(exc, "cause", None)
            why = getattr(cause, "message", None) or str(cause or exc)
            await workflow.execute_activity(
                "trigger.polled",
                Polled(ref, scheduled.isoformat(), failure=f"the poll failed: {why}"),
                start_to_close_timeout=timedelta(minutes=1),
                retry_policy=RetryPolicy(maximum_attempts=10),
            )
            return {"outcome": "refused", "reason": why}
        started = []
        for message in result.messages:
            fired: Fired = await workflow.execute_activity(
                "trigger.fire",
                Fire(ref, scheduled.isoformat(), message),
                result_type=Fired,
                start_to_close_timeout=timedelta(minutes=2),
                retry_policy=RetryPolicy(maximum_attempts=5),  # idempotent: the message's key
            )
            if fired.run_id:
                started.append(fired.run_id)
        await workflow.execute_activity(
            "trigger.polled",
            Polled(ref, scheduled.isoformat(), result=result),
            start_to_close_timeout=timedelta(minutes=1),
            retry_policy=RetryPolicy(maximum_attempts=10),
        )
        return {"outcome": "polled", "runs": started, "position": result.position}


def check_every(elapsed: float) -> float:
    """How soon to look at the run again. A firing stays open until its run ends, and a
    schedule's overlap policy sees the firing, so it must notice promptly: a run ending
    within five minutes is seen within five seconds. A run waiting days for an approval
    is looked at every five minutes, so its history stays small."""
    if elapsed < 30:
        return 1.0
    if elapsed < 300:
        return 5.0
    if elapsed < 3600:
        return 30.0
    return 300.0


def _scheduled_time() -> datetime:
    """When the schedule meant this firing for (a caught-up firing starts later), or
    now for one fired by hand."""
    from temporalio.common import SearchAttributeKey

    key = SearchAttributeKey.for_datetime("TemporalScheduledStartTime")
    scheduled = workflow.info().typed_search_attributes.get(key)
    return (scheduled or workflow.now()).astimezone(UTC)


class TriggerActivities:
    def __init__(self, store: Any, runs: Any, index: Any, reauthorizer: Any) -> None:
        self.store, self.runs, self.index, self.reauthorizer = store, runs, index, reauthorizer

    def all(self) -> list[Any]:
        return [self.prepare, self.fire, self.run_status, self.ended, self.polled]

    @activity.defn(name="trigger.prepare")
    async def prepare(self, req: Fire) -> Prepared:
        """Its kind; for a Gmail trigger, also the rechecks, the previous poll's runs
        recorded, and the poll to run (ADR 0018 §5)."""
        ref = req.ref
        row = await self.store.get(ref.tenant_id, ref.agent_id, ref.name)
        if row is None or row.kind != "gmail":
            return Prepared(kind=row.kind if row else "schedule")
        if row.state != "on":
            return Prepared(kind="gmail", refused="the trigger isn't on")
        scheduled = datetime.fromisoformat(req.scheduled_at)
        refusal = await self._recheck(ref, row)
        if refusal:
            key = f"trigger:{ref.agent_id}/{ref.name}:poll:{scheduled:%Y-%m-%dT%H:%M:%SZ}"
            await self._refused(ref, key, scheduled, refusal, pause=True)
            return Prepared(kind="gmail", refused=refusal)
        if await self._settle(ref):
            return Prepared(kind="gmail", refused="paused: its runs kept failing")
        try:
            poll = await self._poll_request(ref, row, scheduled)
        except Exception as exc:
            why = _why(exc)
            key = f"trigger:{ref.agent_id}/{ref.name}:poll:{scheduled:%Y-%m-%dT%H:%M:%SZ}"
            await self._refused(ref, key, scheduled, why, pause=False)
            return Prepared(kind="gmail", refused=why)
        return Prepared(kind="gmail", queue=await self._queue(ref.tenant_id), poll=poll)

    async def _poll_request(self, ref: FiringRef, row: Any, scheduled: datetime) -> PollRequest:
        from agent_spec import parse_spec

        identity = _owner(ref.tenant_id, row)
        registry = self.runs.registry
        release = await registry.release(identity, ref.agent_id)
        agent = await registry.get(identity, ref.agent_id, release["stable_version"])
        gmail = row.config["gmail"]
        use = parse_spec(agent.spec).connectors[gmail["connector"]]
        bindings = await registry.bindings(identity, ref.agent_id)
        if gmail["connector"] not in bindings:
            raise ValueError(f"'{gmail['connector']}' has no connection bound")
        return PollRequest(
            tenant_id=ref.tenant_id,
            poll_id=f"trgpoll:{ref.agent_id}.{ref.name}:{scheduled:%Y%m%dT%H%M%SZ}",
            owner_id=row.owner_id,
            connector=gmail["connector"],
            connector_id=use.connector_id,
            connector_version=use.version,
            connection_id=bindings[gmail["connector"]],
            package=agent.package,
            position=(row.position or {}).get("history_id"),
            labels=list(gmail.get("labels") or ["INBOX"]),
            from_contains=gmail.get("from_contains", ""),
            subject_contains=gmail.get("subject_contains", ""),
            max_messages=int(gmail.get("max_messages", 20)),
        )

    async def _queue(self, tenant_id: str) -> str:
        """The tenant's run queue: its dedicated pool's, if it has one (#223)."""
        from agent_worker import DEFAULT_TASK_QUEUE

        base = self.runs.task_queue or DEFAULT_TASK_QUEUE
        callers = getattr(self.runs, "callers", None)
        pool = (await callers.limits(tenant_id)).worker_pool if callers is not None else None
        return f"{base}.{pool}" if pool else base

    async def _settle(self, ref: FiringRef) -> bool:
        """Record how the previous polls' runs ended. True if that paused the trigger."""
        for firing in await self.store.firings(ref.tenant_id, ref.agent_id, ref.name, 50):
            if firing["outcome"] != "started" or not firing["run_id"]:
                continue
            row = await self.index.get(ref.tenant_id, firing["run_id"])
            if row is None or row.status not in TERMINAL:
                continue
            outcome = "succeeded" if row.status == "succeeded" else "failed"
            failures = await self.store.record(
                ref.tenant_id, ref.agent_id, ref.name, firing["key"], outcome,
                run_id=firing["run_id"],
                reason=None if outcome == "succeeded" else f"the run ended {row.status}: "
                f"{row.reason}",
            )  # fmt: skip
            if outcome == "failed" and failures >= _failures_to_pause():
                await self._pause(ref, f"{failures} runs in a row failed; the last ended "
                                       f"{row.status} ({row.reason})")  # fmt: skip
                return True
        return False

    @activity.defn(name="trigger.polled")
    async def polled(self, req: Polled) -> None:
        """Save where the poll got to; a refused poll counts as a failure."""
        ref = req.ref
        scheduled = datetime.fromisoformat(req.scheduled_at)
        key = f"trigger:{ref.agent_id}/{ref.name}:poll:{scheduled:%Y-%m-%dT%H:%M:%SZ}"
        if req.failure is not None:
            await self.store.checked(ref.tenant_id, ref.agent_id, ref.name,
                                     f"couldn't check: {req.failure}")  # fmt: skip
            await self._refused(ref, key, scheduled, req.failure, pause=False)
            return
        result = req.result
        assert result is not None  # noqa: S101 - one of the two is always set
        await self.store.checked(ref.tenant_id, ref.agent_id, ref.name, _found(result))
        row = await self.store.get(ref.tenant_id, ref.agent_id, ref.name)
        position = dict(row.position if row else {}) | {"history_id": result.position}
        await self.store.save_position(ref.tenant_id, ref.agent_id, ref.name, position)
        if result.gap:
            await self.store.record(ref.tenant_id, ref.agent_id, ref.name, key, "skipped",
                                    scheduled_at=scheduled, reason="Gmail no longer had its "
                                    "position: it starts again from now, and mail in between "
                                    "was missed")  # fmt: skip
        elif result.started:
            await self.store.record(ref.tenant_id, ref.agent_id, ref.name, key, "skipped",
                                    scheduled_at=scheduled,
                                    reason="turned on: new mail counts from now")  # fmt: skip

    @activity.defn(name="trigger.fire")
    async def fire(self, req: Fire) -> Fired:
        from .triggers import firing_key, mapped_input

        ref = req.ref
        scheduled = datetime.fromisoformat(req.scheduled_at)
        key = firing_key(ref.agent_id, ref.name, scheduled)
        if req.message is not None:  # one run per message, however many polls see it
            key = f"trigger:{ref.agent_id}/{ref.name}:msg:{req.message['id']}"
        row = await self.store.get(ref.tenant_id, ref.agent_id, ref.name)
        if row is None or row.state != "on":
            return Fired("skipped", key, reason="the trigger isn't on")
        refusal = await self._recheck(ref, row)
        if refusal:
            return await self._refused(ref, key, scheduled, refusal, pause=True)
        previous = [f for f in await self.store.firings(ref.tenant_id, ref.agent_id, ref.name, 5)
                    if f["scheduled_at"] and f["scheduled_at"] < scheduled.isoformat()]  # fmt: skip
        provided = {
            "scheduled_at": scheduled.isoformat(),
            "previous_at": previous[0]["scheduled_at"] if previous else None,
            "message": req.message,
        }
        identity = _owner(ref.tenant_id, row)
        try:
            run = await self.runs.create(
                identity,
                ref.agent_id,
                mapped_input(row.config, provided),
                idempotency_key=key,
                wait=0.0,
                channel="trigger",
                trigger_name=ref.name,
            )
            run_id = run["id"]
        except Exception as exc:
            from .runs import Started

            if not isinstance(exc, Started):
                return await self._refused(ref, key, scheduled, _why(exc), pause=False)
            run_id = exc.view["id"]
        await self.store.record(ref.tenant_id, ref.agent_id, ref.name, key, "started",
                                scheduled_at=scheduled, run_id=run_id)  # fmt: skip
        return Fired("started", key, run_id=run_id)

    async def _recheck(self, ref: FiringRef, row: Any) -> str | None:
        """Why the owner can't run it now, or None (ADR 0018 §2)."""
        from agent_worker.authorization import Refused

        if row.authorized_until <= datetime.now(UTC):
            return f"{row.owner_id}'s authorization lapsed: they renew it by resuming it"
        try:
            await self.reauthorizer.recheck(
                {"tenant_id": ref.tenant_id, "principal_id": row.owner_id, "principal_kind": "user"}
            )
        except Refused as exc:
            return f"its owner can't run it: {exc}"
        return None

    async def _refused(
        self, ref: FiringRef, key: str, scheduled: datetime, why: str, *, pause: bool
    ) -> Fired:
        failures = await self.store.record(ref.tenant_id, ref.agent_id, ref.name, key, "refused",
                                           scheduled_at=scheduled, reason=why)  # fmt: skip
        if pause:  # the owner can't: no point trying again until someone acts
            await self._pause(ref, why)
        elif failures >= _failures_to_pause():
            await self._pause(ref, f"{failures} firings in a row failed; the last: {why}")
        return Fired("refused", key, reason=why)

    async def _pause(self, ref: FiringRef, why: str) -> None:
        from .triggers import pause_schedule

        await self.store.pause(ref.tenant_id, ref.agent_id, ref.name, why)
        await pause_schedule(activity.client(), ref.tenant_id, ref.agent_id, ref.name, why)
        log.warning("trigger %s.%s paused: %s", ref.agent_id, ref.name, why)

    @activity.defn(name="trigger.run_status")
    async def run_status(self, tenant_id: str, run_id: str) -> list[Any]:
        row = await self.index.get(tenant_id, run_id)
        return [row.status if row else "failed", row.reason if row else "the run is gone"]

    @activity.defn(name="trigger.ended")
    async def ended(self, req: Ended) -> None:
        ref = req.ref
        outcome = "succeeded" if req.status == "succeeded" else "failed"
        failures = await self.store.record(
            ref.tenant_id, ref.agent_id, ref.name, req.firing_key, outcome,
            scheduled_at=datetime.fromisoformat(req.scheduled_at), run_id=req.run_id,
            reason=None if outcome == "succeeded" else f"the run ended {req.status}: {req.reason}",
        )  # fmt: skip
        if outcome == "failed" and failures >= _failures_to_pause():
            await self._pause(
                ref, f"{failures} runs in a row failed; the last ended {req.status} ({req.reason})"
            )


def _found(result: Any) -> str:
    """What a poll found, in words (#277)."""
    if result.gap:
        return "Gmail had lost its place: counting new mail from now (some may be missed)"
    if result.started:
        return "counting new mail from now"
    n = len(result.messages)
    return "nothing new" if n == 0 else f"{n} new matching email{'' if n == 1 else 's'}"


def _owner(tenant_id: str, row: Any) -> Any:
    """The owner, with the roles they held when they turned it on (ADR 0018 §2)."""
    from .identity import Identity

    return Identity(
        tenant_id=tenant_id,
        principal_id=row.owner_id,
        kind="user",
        roles=frozenset(row.owner_roles),
        credential="oidc",
        approver_roles=frozenset(row.approver_roles),
    )


def _why(exc: Exception) -> str:
    return f"{type(exc).__name__}: {exc}"[:500]


def _failures_to_pause() -> int:
    from platform_db.triggers import FAILURES_TO_PAUSE

    return FAILURES_TO_PAUSE


def build(client: Any, store: Any, runs: Any, index: Any, reauthorizer: Any) -> Any:
    from temporalio.worker import Worker

    from agent_worker.worker import workflow_runner

    activities = TriggerActivities(store, runs, index, reauthorizer)
    return Worker(
        client,
        task_queue=TRIGGERS_QUEUE,
        workflows=[TriggerFiringWorkflow],
        activities=activities.all(),
        workflow_runner=workflow_runner(),
        graceful_shutdown_timeout=timedelta(seconds=60),
    )


def main() -> None:
    import os
    import signal

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")

    async def serve() -> None:
        from agent_connections import ConnectionService
        from agent_worker.authorization import Reauthorizer
        from platform_db import Database
        from platform_db.runs import RunIndex
        from platform_db.triggers import TriggerStore

        from .service import _NoSecrets, callers_from_env, registry_from_env, runs_from_env

        db = await Database.connect(
            os.environ["AGENT_BUILDER_DATABASE_URL"], role="agent_builder_app"
        )
        registry = registry_from_env(db, builds=False)  # it never publishes
        runs = await runs_from_env(db, registry, callers_from_env(db))
        reauthorizer = Reauthorizer(db, ConnectionService(db, _NoSecrets(), registry.catalog))
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, stop.set)
        async with build(runs.client, TriggerStore(db), runs, RunIndex(db), reauthorizer):
            log.info("triggers worker on %s", TRIGGERS_QUEUE)
            await stop.wait()
        await db.close()

    asyncio.run(serve())
