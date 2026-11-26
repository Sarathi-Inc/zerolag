"""Triggers: agents that start themselves (ADR 0018, #241).

A version's spec declares its triggers; a person turns one on, and becomes its owner:
its runs run as them. Each trigger that's on has a Temporal Schedule, which starts a
short `TriggerFiring` workflow on the `triggers` queue (`trigger_worker`). The firing
rechecks the owner, then admits the run through `Runs.create`, the same admission as a
run started by hand, and waits for it to end, so overlap applies to runs and failures
can be counted. Three in a row pause the trigger.

Roles come only in a sign-in token, so the roles that allowed a trigger are recorded
when it's turned on and trusted until `authorized_until` (30 days by default),
renewed when its owner turns it on again or resumes it.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from .identity import Identity, NotAuthorized
from .registry import ALLOWED, AgentNotFound, require

log = logging.getLogger(__name__)

TRIGGERS_QUEUE = "triggers"
AUTHORIZATION_DAYS = 30.0
WORKFLOW = "TriggerFiring"


class TriggerRefused(Exception):
    """It can't be turned on, or changed, as asked."""


class TriggerNotFound(Exception):
    pass


@dataclass
class FiringRef:
    """What a schedule's firing carries: which trigger. Everything else is read fresh."""

    tenant_id: str
    agent_id: str
    name: str
    now: bool = False  # fired by hand (`/fire`), not by its schedule


def schedule_id(tenant_id: str, agent_id: str, name: str) -> str:
    from agent_worker.ids import trigger_schedule_id

    return trigger_schedule_id(tenant_id, agent_id, name)


def firing_key(agent_id: str, name: str, scheduled_at: datetime) -> str:
    """The idempotency key of a firing's run: a retried firing joins the same run."""
    stamp = scheduled_at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    return f"trigger:{agent_id}/{name}:{stamp}"


def mapped_input(config: dict[str, Any], provided: dict[str, Any]) -> dict[str, Any]:
    """The run's input from the trigger's mapping and what the firing provides."""
    made: dict[str, Any] = {}
    for key, value in (config.get("input") or {}).items():
        if "const" in value:
            made[key] = value["const"]
            continue
        path = value["ref"].split(".")[1:]  # trigger.<provided>[.<field>]
        found: Any = provided.get(path[0])
        for part in path[1:]:
            found = found.get(part) if isinstance(found, dict) else None
        made[key] = found
    return made


# --- Temporal Schedules ------------------------------------------------------------------


async def ensure_schedule(client: Any, tenant_id: str, row: Any) -> None:
    """The trigger's schedule, created or brought up to date, paused if it is."""
    from temporalio.client import (
        Schedule,
        ScheduleActionStartWorkflow,
        ScheduleAlreadyRunningError,
        ScheduleIntervalSpec,
        ScheduleOverlapPolicy,
        SchedulePolicy,
        ScheduleSpec,
        ScheduleState,
        ScheduleUpdate,
    )

    config = row.config
    if row.kind == "schedule":
        spec = ScheduleSpec(
            cron_expressions=[config["schedule"]["cron"]],
            time_zone_name=config["schedule"].get("timezone", "UTC"),
        )
    else:  # a poll (#242)
        minutes = config["gmail"].get("every_minutes", 5)
        spec = ScheduleSpec(intervals=[ScheduleIntervalSpec(every=timedelta(minutes=minutes))])
    overlap = {
        "skip": ScheduleOverlapPolicy.SKIP,
        "buffer_one": ScheduleOverlapPolicy.BUFFER_ONE,
        "allow_all": ScheduleOverlapPolicy.ALLOW_ALL,
    }[config.get("overlap", "skip")]
    sid = schedule_id(tenant_id, row.agent_id, row.name)
    schedule = Schedule(
        action=ScheduleActionStartWorkflow(
            WORKFLOW,
            FiringRef(tenant_id, row.agent_id, row.name),
            id=sid,  # Temporal appends each firing's scheduled time
            task_queue=TRIGGERS_QUEUE,
        ),
        spec=spec,
        policy=SchedulePolicy(
            overlap=overlap,
            # At least a minute: Temporal's own default is a year of catching up.
            catchup_window=timedelta(minutes=max(1, config.get("catchup_minutes", 10))),
        ),
        state=ScheduleState(
            paused=row.state == "paused", note=row.paused_reason or f"{row.agent_id}.{row.name}"
        ),
    )
    try:
        await client.create_schedule(sid, schedule)
    except ScheduleAlreadyRunningError:
        await client.get_schedule_handle(sid).update(lambda _: ScheduleUpdate(schedule=schedule))


async def pause_schedule(client: Any, tenant_id: str, agent_id: str, name: str, why: str) -> None:
    from temporalio.service import RPCError

    try:
        await client.get_schedule_handle(schedule_id(tenant_id, agent_id, name)).pause(note=why)
    except RPCError as exc:
        if not _gone(exc):
            raise


async def delete_schedule(client: Any, tenant_id: str, agent_id: str, name: str) -> None:
    from temporalio.service import RPCError

    try:
        await client.get_schedule_handle(schedule_id(tenant_id, agent_id, name)).delete()
    except RPCError as exc:
        if not _gone(exc):
            raise


def _gone(exc: Any) -> bool:
    """The schedule isn't there. Temporal says so with NOT_FOUND, worded "not found" or,
    for one already deleted, "workflow execution already completed" (#276)."""
    from temporalio.service import RPCStatusCode

    return exc.status == RPCStatusCode.NOT_FOUND or "not found" in str(exc).lower()


async def next_firings(client: Any, tenant_id: str, agent_id: str, name: str) -> list[str]:
    from temporalio.service import RPCError

    try:
        described = await client.get_schedule_handle(
            schedule_id(tenant_id, agent_id, name)
        ).describe()
    except RPCError:
        return []
    return [t.astimezone(UTC).isoformat() for t in described.info.next_action_times[:5]]


# --- the service the API uses ------------------------------------------------------------


class Triggers:
    def __init__(
        self,
        registry: Any,
        client: Any,
        store: Any,  # platform_db.triggers.TriggerStore
        *,
        authorization_days: float = AUTHORIZATION_DAYS,
    ) -> None:
        self.registry, self.client, self.store = registry, client, store
        self.authorization_days = authorization_days

    async def _declared(self, identity: Identity, agent_id: str, name: str) -> tuple[str, Any]:
        """The stable version, and the trigger it declares under `name`."""
        from agent_spec import parse_spec

        release = await self.registry.release(identity, agent_id)
        version = release["stable_version"]
        agent = await self.registry.get(identity, agent_id, version)
        trigger = parse_spec(agent.spec).triggers.get(name)
        return version, trigger

    async def turn_on(self, identity: Identity, agent_id: str, name: str) -> dict[str, Any]:
        """On, as the caller: its runs run as them, with the roles they hold now."""
        require(identity, "run", agent_id=agent_id)
        require(identity, "triggers", agent_id=agent_id)
        if identity.kind != "user":
            raise TriggerRefused("a trigger runs as a person: an API key can't own one")
        version, trigger = await self._declared(identity, agent_id, name)
        if trigger is None:
            raise TriggerRefused(f"{agent_id} {version} declares no trigger '{name}'")
        await self._bound(identity, agent_id, version)
        row = await self.store.turn_on(
            identity.tenant_id,
            agent_id,
            name,
            kind=trigger.kind,
            version=version,
            config=trigger.model_dump(mode="json", exclude_none=True),
            owner_id=identity.principal_id,
            owner_roles=sorted(identity.roles),
            approver_roles=sorted(identity.approver_roles),
            authorized_until=datetime.now(UTC) + timedelta(days=self.authorization_days),
        )
        await ensure_schedule(self.client, identity.tenant_id, row)
        log.info("trigger %s.%s turned on by %s", agent_id, name, identity.principal_id)
        return await self._view(identity.tenant_id, row)

    async def _bound(self, identity: Identity, agent_id: str, version: str) -> None:
        from agent_spec import parse_spec
        from agent_spec.catalog import PLATFORM_CONNECTOR

        agent = await self.registry.get(identity, agent_id, version)
        bindings = await self.registry.bindings(identity, agent_id)
        unbound = sorted(
            n
            for n, use in parse_spec(agent.spec).connectors.items()
            if use.connector_id != PLATFORM_CONNECTOR and n not in bindings
        )
        if unbound:
            raise TriggerRefused(
                f"bind a connection for {', '.join(unbound)} first: its runs need them"
            )

    async def _mine(self, identity: Identity, agent_id: str, name: str) -> Any:
        """The trigger, if the caller may see it: its owner, or one who manages triggers."""
        row = await self.store.get(identity.tenant_id, agent_id, name)
        if row is None:
            raise TriggerNotFound(f"{agent_id} has no trigger '{name}' that's been turned on")
        manager = bool(identity.roles & set(ALLOWED["triggers"]))
        if row.owner_id != identity.principal_id and not manager:
            raise TriggerNotFound(f"{agent_id} has no trigger '{name}' that's been turned on")
        return row

    async def pause(self, identity: Identity, agent_id: str, name: str) -> dict[str, Any]:
        row = await self._mine(identity, agent_id, name)
        why = f"paused by {identity.principal_id}"
        await self.store.pause(identity.tenant_id, agent_id, name, why)
        await pause_schedule(self.client, identity.tenant_id, agent_id, name, why)
        return await self._view(identity.tenant_id, await self.store.get(
            identity.tenant_id, row.agent_id, row.name))  # fmt: skip

    async def resume(self, identity: Identity, agent_id: str, name: str) -> dict[str, Any]:
        """Resuming is always explicit. Its owner resuming it renews their authorization;
        someone else can resume it only while the owner's is still good."""
        row = await self._mine(identity, agent_id, name)
        if row.owner_id == identity.principal_id:
            return await self.turn_on(identity, agent_id, name)
        if row.authorized_until <= datetime.now(UTC):
            raise TriggerRefused(
                "its owner's authorization has lapsed: they resume it, or you turn it on as yours"
            )
        require(identity, "triggers", agent_id=agent_id)
        version, trigger = await self._declared(identity, agent_id, name)
        if trigger is None:
            raise TriggerRefused(f"{agent_id} {version} no longer declares '{name}'")
        row = await self.store.turn_on(
            identity.tenant_id, agent_id, name, kind=row.kind, version=version,
            config=trigger.model_dump(mode="json", exclude_none=True), owner_id=row.owner_id,
            owner_roles=row.owner_roles, approver_roles=row.approver_roles,
            authorized_until=row.authorized_until,
        )  # fmt: skip
        await ensure_schedule(self.client, identity.tenant_id, row)
        return await self._view(identity.tenant_id, row)

    async def fire(self, identity: Identity, agent_id: str, name: str) -> dict[str, Any]:
        """Fire it now, once, through the same path as its schedule."""
        row = await self._mine(identity, agent_id, name)
        if row.state != "on":
            raise TriggerRefused(f"'{name}' is paused: resume it first")
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
        await self.client.start_workflow(
            WORKFLOW,
            FiringRef(identity.tenant_id, agent_id, name, now=True),
            id=f"{schedule_id(identity.tenant_id, agent_id, name)}-now-{stamp}",
            task_queue=TRIGGERS_QUEUE,
        )
        return {"fired": True, "trigger": await self._view(identity.tenant_id, row)}

    async def delete(self, identity: Identity, agent_id: str, name: str) -> None:
        await self._mine(identity, agent_id, name)
        await delete_schedule(self.client, identity.tenant_id, agent_id, name)
        await self.store.delete(identity.tenant_id, agent_id, name)

    async def stop(self, tenant_id: str, agent_id: str, why: str) -> int:
        """Every trigger of an agent that was unpublished (#276): paused, its schedule
        gone. Each keeps its firings; it's turned on again only explicitly."""
        stopped = 0
        for row in await self.store.list(tenant_id, agent_id=agent_id):
            await delete_schedule(self.client, tenant_id, agent_id, row.name)
            if row.state == "on":
                await self.store.pause(tenant_id, agent_id, row.name, why)
            stopped += 1
        return stopped

    async def list(self, identity: Identity, agent_id: str | None = None) -> list[dict[str, Any]]:
        require(identity, "run")
        manager = bool(identity.roles & set(ALLOWED["triggers"]))
        rows = await self.store.list(
            identity.tenant_id,
            owner_id=None if manager else identity.principal_id,
            agent_id=agent_id,
        )
        return [await self._view(identity.tenant_id, r) for r in rows]

    async def get(self, identity: Identity, agent_id: str, name: str) -> dict[str, Any]:
        return await self._view(identity.tenant_id, await self._mine(identity, agent_id, name))

    async def _view(self, tenant_id: str, row: Any) -> dict[str, Any]:
        return row.public() | {
            "next_firings": await next_firings(self.client, tenant_id, row.agent_id, row.name)
            if row.state == "on"
            else [],
            "firings": await self.store.firings(tenant_id, row.agent_id, row.name),
        }

    async def follow_release(self, identity: Identity, agent_id: str) -> None:
        """The stable release changed: each trigger that's on fires as the new version
        declares it, or pauses if it no longer does. A release never turns one on."""
        try:
            version = (await self.registry.release(identity, agent_id))["stable_version"]
        except AgentNotFound:
            return
        for row in await self.store.list(identity.tenant_id, agent_id=agent_id):
            _, trigger = await self._declared(identity, agent_id, row.name)
            if trigger is None:
                why = f"{agent_id} {version} doesn't declare '{row.name}'"
                await self.store.pause(identity.tenant_id, agent_id, row.name, why)
                await pause_schedule(self.client, identity.tenant_id, agent_id, row.name, why)
                continue
            config = trigger.model_dump(mode="json", exclude_none=True)
            if config != row.config or version != row.version:
                await self.store.update_config(
                    identity.tenant_id, agent_id, row.name, version, config
                )
                row = await self.store.get(identity.tenant_id, agent_id, row.name)
                await ensure_schedule(self.client, identity.tenant_id, row)


__all__ = [
    "TRIGGERS_QUEUE",
    "FiringRef",
    "NotAuthorized",
    "TriggerNotFound",
    "TriggerRefused",
    "Triggers",
    "firing_key",
    "mapped_input",
    "schedule_id",
]
