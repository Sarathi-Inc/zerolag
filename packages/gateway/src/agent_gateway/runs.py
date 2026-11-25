"""Runs: the six canonical operations behind the REST API (ADR 0012 §4-5, #139).

`create` admits a run in ADR 0012's order:

1. authenticate (the request's identity);
2. authorise the operation and the agent;
3. apply the caller's and tenant's limits (#140);
4. resolve the published version, its package and its connection bindings;
5. pin the rate card;
6. check the tenant has credit to start;
7. record the run in the index, then start it.

The run's context is built here and only here: tenant, principal, the caller's
connector actions (#24), and the admin-set bindings (#22). Nothing in the request can
name a tenant, a principal or a connection.

Who sees a run: its caller, and anyone allowed to `see_all_runs`. To everyone else,
including other tenants, it doesn't exist (`execution_not_found`), so a run ID reveals
nothing.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from .identity import Identity, NotAuthorized
from .registry import ALLOWED, AgentNotFound, Published, require


class BudgetExceeded(Exception):
    pass


class NotFinished(Exception):
    """The run is still going: its result isn't known yet."""

    def __init__(self, view: dict[str, Any]) -> None:
        super().__init__("the run hasn't finished")
        self.view = view


class Started(Exception):
    """Admitted, but it didn't settle within the synchronous budget: answer 202."""

    def __init__(self, view: dict[str, Any]) -> None:
        super().__init__("started")
        self.view = view


def _iso(epoch: float | None) -> str | None:
    return None if epoch is None else datetime.fromtimestamp(epoch, UTC).isoformat()


def reason_of(record: Any) -> str | None:
    """Why a run stopped: `timeout`, `cancelled`, or the error's code (#16)."""
    status = record.status.value
    if status == "cancelled":
        return "cancelled"
    if status == "failed":
        error = record.error or {}
        return error.get("reason") or error.get("code")
    return None


def pending_view(entry: dict[str, Any]) -> dict[str, Any]:
    """A paused approval or wait, without its token: the gateway holds that. Its
    deadlines are ISO 8601, like the run's."""
    view = {k: v for k, v in entry.items() if k != "token"}
    for key in ("expires_at", "deadline_at"):
        if isinstance(view.get(key), int | float):
            view[key] = _iso(view[key])
    return view


log = logging.getLogger(__name__)


class Runs:
    def __init__(
        self,
        registry: Any,
        client: Any,  # temporalio Client, with the platform's data converter
        index: Any,  # platform_db.runs.RunIndex
        *,
        catalog: Any = None,
        task_queue: str | None = None,
        rate_card: Any = None,
        connections: Any = None,  # agent_connections ConnectionService
        ledger: Any = None,  # platform_db.ledger.Ledger
        package_key: str | None = None,  # the cosign public key packages are signed with
        package_registry: Any = None,
        package_cosign: Any = None,  # agent_packaging.Cosign, for an insecure registry
        files: Any = None,  # platform_db.files.FileIndex: files in runs' input (#244)
        callers: Any = None,  # platform_db.callers.CallerLimits: active runs, the plan (#140)
        sync_budget: float = 10.0,
        authorization_seconds: float = 3600.0,  # then rechecked before a connector call (#26)
    ) -> None:
        self.registry, self.client, self.index = registry, client, index
        self.catalog = catalog
        self.task_queue = task_queue
        self.rate_card = rate_card
        self.connections = connections
        self.ledger = ledger
        self.package_key = package_key
        self.package_registry = package_registry
        self.package_cosign = package_cosign
        self.files = files
        self.sync_budget = sync_budget
        self.callers = callers
        self.authorization_seconds = authorization_seconds
        self._readers: OrderedDict[tuple[str, str, str], Any] = OrderedDict()

    # --- engines -------------------------------------------------------------------------

    def _engine_kwargs(self, context: Any) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "context": context,
            "catalog": self.catalog,
            "rate_card": self.rate_card,
            "settle_timeout": self.sync_budget,
        }
        if self.task_queue:
            kwargs["task_queue"] = self.task_queue
        return kwargs

    async def _runner(
        self,
        identity: Identity,
        agent: Published,
        bindings: dict[str, str],
        plan: dict[str, Any] | None = None,
        pool: str | None = None,
        files: tuple[str, ...] = (),
    ):
        """The engine that starts this caller's run: its context is the trusted envelope.
        A tenant with a dedicated pool (#223) has its runs admitted to that pool's queue,
        which only the pool's workers poll: never shared ones, and while the pool is down,
        the run waits there."""
        from agent_engine import RunContext
        from agent_spec import parse_spec
        from agent_worker import TemporalEngine

        context = RunContext(
            tenant_id=identity.tenant_id,
            principal_id=identity.principal_id,
            principal_kind=identity.kind,
            connector_actions=identity.connector_actions,
            connections=bindings or None,
            credential=None if identity.credential == "oidc" else identity.credential,
            files=files or None,  # its file scope (ADR 0019 §4)
            authorized_until=time.time() + self.authorization_seconds,
        )
        kwargs = {
            **self._engine_kwargs(context),
            "connections": self.connections,
            "plan_limits": plan or None,  # only tightens the spec's limits
        }
        if pool:
            from agent_worker import DEFAULT_TASK_QUEUE

            kwargs["task_queue"] = f"{self.task_queue or DEFAULT_TASK_QUEUE}.{pool}"
        if agent.package and self.package_key:
            return await TemporalEngine.from_package(
                self.client,
                agent.package,
                public_key=self.package_key,
                registry=self.package_registry,
                cosign=self.package_cosign,
                **kwargs,
            )
        return TemporalEngine(self.client, parse_spec(agent.spec), **kwargs)

    async def _reader(self, tenant_id: str, agent_id: str, version: str):
        """An engine for reading and steering a tenant's runs of one version. Cached:
        building one validates the spec."""
        from agent_engine import RunContext
        from agent_spec import parse_spec
        from agent_worker import TemporalEngine

        key = (tenant_id, agent_id, version)
        if key in self._readers:
            self._readers.move_to_end(key)
            return self._readers[key]
        agent = await self.registry.version(tenant_id, agent_id, version)
        if agent is None:
            raise AgentNotFound(f"no agent '{agent_id}' {version}")
        context = RunContext(tenant_id=tenant_id, principal_id="gateway", principal_kind="service")
        engine = TemporalEngine(self.client, parse_spec(agent.spec), **self._engine_kwargs(context))
        self._readers[key] = engine
        while len(self._readers) > 256:
            self._readers.popitem(last=False)
        return engine

    # --- create_run ----------------------------------------------------------------------

    async def create(
        self,
        identity: Identity,
        agent_id: str,
        input: dict[str, Any],
        *,
        version: str | None = None,
        idempotency_key: str | None = None,
        wait: float | None = None,  # how long to wait for it to settle (default: sync_budget)
        channel: str = "rest",  # where it's started from: rest, mcp, a2a or trigger (#191)
        context_id: str | None = None,  # an A2A client's contextId (#206)
        trigger_name: str | None = None,  # the trigger that started it (ADR 0018)
        conversation: dict[str, Any] | None = None,  # a chat agent's (ADR 0020 §2)
        # Before anything is recorded or started, with the run's ID: a conversation takes
        # its one-message-at-a-time lock here, and raising stops the run (ADR 0020 §2).
        before_admit: Callable[[str], Awaitable[None]] | None = None,
    ) -> dict[str, Any]:
        """Returns the settled run; raises Started if it didn't settle in time."""
        from agent_engine.errors import ConnectionRequired
        from agent_spec import parse_spec
        from agent_spec.catalog import PLATFORM_CONNECTOR

        require(identity, "run", agent_id=agent_id)
        # (3) The caller's rate was taken with the request; the tenant's active runs are
        # counted when the run is recorded, below; the plan tightens the spec.
        limits = await self.callers.limits(identity.tenant_id) if self.callers else None
        # The release decides the version (a canary's share, #37), unless one is asked for.
        version = await self.registry.choose(
            identity, agent_id, version=version, idempotency_key=idempotency_key
        )
        agent = await self.registry.get(identity, agent_id, version)
        bindings = await self.registry.bindings(identity, agent_id)
        spec = parse_spec(agent.spec)
        unbound = sorted(
            name
            for name, use in spec.connectors.items()
            if use.connector_id != PLATFORM_CONNECTOR and name not in bindings
        )
        if unbound:
            raise ConnectionRequired(
                f"an admin must bind a connection for {', '.join(unbound)} before this agent runs"
            )
        if self.ledger is not None:
            balance = await self.ledger.balance(identity.tenant_id)
            if balance.available <= 0:
                raise BudgetExceeded("the tenant has no credit left to start a run")
        # Files in its input (ADR 0019 §4): the caller's own, clean, of the right type;
        # as canonical references, and the run's file scope.
        from .files import admit_files

        input, scope = await admit_files(self.files, identity, spec.contract.input, input)
        engine = await self._runner(
            identity,
            agent,
            bindings,
            limits.plan if limits else None,
            limits.worker_pool if limits else None,
            scope,
        )
        # A retry joins the same run, but one caller's key never joins another's run.
        key = f"{identity.principal_id}:{idempotency_key}" if idempotency_key else None
        # The run's own limits: the spec's, tightened by the plan.
        deadline = datetime.now(UTC) + timedelta(seconds=engine.spec.limits.max_duration_seconds)

        async def record(execution_id: str) -> None:
            if before_admit is not None:
                await before_admit(execution_id)
            await self.index.admit(
                identity.tenant_id,
                execution_id,
                agent_id=agent.agent_id,
                agent_version=agent.version,
                principal_id=identity.principal_id,
                principal_kind=identity.kind,
                idempotency_key=idempotency_key,
                deadline_at=deadline,
                max_active=limits.max_active_runs if limits else None,
                channel=channel,
                context_id=context_id,
                trigger_name=trigger_name,
            )
            # Readable from the start, whether or not a worker is up yet (#239).
            await self._save_admitted(
                identity.tenant_id, execution_id, agent, identity.principal_id, deadline
            )

        execution_id = await engine.admit(
            input, key, before_start=record, conversation=conversation
        )
        if scope:  # the uploads it uses last as long as its own files
            await self.files.keep_for_run(identity.tenant_id, list(scope))
        from agent_telemetry import annotate_request

        annotate_request(  # the gateway's request span, for this run (#38)
            execution__id=execution_id,
            agent__id=agent.agent_id,
            agent__version=agent.version,
            run__channel=channel,
        )
        row = await self.index.get(identity.tenant_id, execution_id)  # a retry's, if joined
        return await self._settle(identity.tenant_id, engine, execution_id, wait) | {
            "channel": row.channel if row else channel,
            "context_id": row.context_id if row else context_id,
        }

    async def _settle(
        self, tenant_id: str, engine: Any, execution_id: str, wait: float | None = None
    ) -> dict[str, Any]:
        try:
            record = await self._settled(
                tenant_id, engine, execution_id, self.sync_budget if wait is None else wait
            )
        except TimeoutError:
            row = await self.index.get(tenant_id, execution_id)
            raise Started(
                {
                    "id": execution_id,
                    "status": "running",
                    "deadline_at": row.deadline_at.isoformat() if row else None,
                    "status_url": f"/v1/runs/{execution_id}",
                    "context_id": row.context_id if row else None,
                }
            ) from None
        return await self._view(tenant_id, record)

    # --- the saved state (#239) ---------------------------------------------------------

    async def _save_admitted(
        self, tenant_id: str, execution_id: str, agent: Any, principal_id: str, deadline: datetime
    ) -> None:
        from agent_worker.run_state import FIRST_SEQ, admitted_model, encode_state

        model = admitted_model(
            execution_id=execution_id,
            agent_id=agent.agent_id,
            agent_version=agent.version,
            principal_id=principal_id,
            started_at=time.time(),
            deadline_at=deadline.timestamp(),
        )
        data = await encode_state(
            self.client.data_converter, self.client.namespace, execution_id, model
        )
        await self.index.save_state(tenant_id, execution_id, FIRST_SEQ, data)

    async def _current(self, tenant_id: str, row: Any) -> Any:
        """The run as its workflow last saved it, read from the database: no worker needs
        to be running. A run from before #239 has no saved state: its workflow answers."""
        if row.state is not None:
            from agent_worker.run_state import decode_state

            return await decode_state(
                self.client.data_converter, self.client.namespace, row.execution_id, row.state
            )
        engine = await self._reader(tenant_id, row.agent_id, row.agent_version)
        return await engine.get(row.execution_id)

    async def _settled(self, tenant_id: str, engine: Any, execution_id: str, timeout: float) -> Any:
        """The run once it's no longer running (waiting, finished or stuck), or TimeoutError."""
        from agent_engine.state import RunStatus

        deadline = time.monotonic() + timeout
        delay = 0.05  # prompt for quick runs, backing off to a read every half second
        while True:
            row = await self.index.get(tenant_id, execution_id)
            if row is not None and row.state is None:  # from before #239
                return await engine.settled(
                    execution_id, timeout=max(deadline - time.monotonic(), 0.1)
                )
            if row is not None:
                record = await self._current(tenant_id, row)
                if record.status is not RunStatus.RUNNING:
                    return record
            if time.monotonic() > deadline:
                raise TimeoutError(f"run {execution_id} did not settle within {timeout}s")
            await asyncio.sleep(delay)
            delay = min(delay * 1.5, 0.5)

    # --- reading -------------------------------------------------------------------------

    async def _visible(self, identity: Identity, execution_id: str) -> Any:
        """The run's index row, if this caller may see it; otherwise it doesn't exist."""
        from agent_engine.errors import ExecutionNotFound

        require(identity, "run")
        row = await self.index.get(identity.tenant_id, execution_id)
        if row is None:
            raise ExecutionNotFound(execution_id)
        own = row.principal_id == identity.principal_id
        if not own and not identity.roles & set(ALLOWED["see_all_runs"]):
            raise ExecutionNotFound(execution_id)
        if identity.agents is not None and row.agent_id not in identity.agents:
            raise ExecutionNotFound(execution_id)
        return row

    async def _record(self, identity: Identity, execution_id: str) -> tuple[Any, Any]:
        row = await self._visible(identity, execution_id)
        engine = await self._reader(identity.tenant_id, row.agent_id, row.agent_version)
        return engine, await self._current(identity.tenant_id, row)

    async def get(self, identity: Identity, execution_id: str) -> dict[str, Any]:
        row = await self._visible(identity, execution_id)
        view = await self._view(identity.tenant_id, await self._current(identity.tenant_id, row))
        return view | {"channel": row.channel, "context_id": row.context_id}

    async def wait(self, identity: Identity, execution_id: str, seconds: float) -> dict[str, Any]:
        """The run once it's no longer running, or as it stands after `seconds`: for a
        caller that can't wait between checks itself (a model, over MCP; #192)."""
        row = await self._visible(identity, execution_id)
        engine = await self._reader(identity.tenant_id, row.agent_id, row.agent_version)
        try:
            record = await self._settled(identity.tenant_id, engine, execution_id, seconds)
        except TimeoutError:
            row = await self.index.get(identity.tenant_id, execution_id) or row
            record = await self._current(identity.tenant_id, row)
        return await self._view(identity.tenant_id, record) | {"channel": row.channel}

    async def result(self, identity: Identity, execution_id: str) -> dict[str, Any]:
        _, record = await self._record(identity, execution_id)
        view = await self._view(identity.tenant_id, record)
        if not record.status.terminal:
            raise NotFinished(view)
        if record.status.value == "succeeded":
            return {"id": execution_id, "status": "succeeded", "output": record.output}
        return {
            "id": execution_id,
            "status": record.status.value,
            "reason": view["reason"],
            "error": record.error,
        }

    async def _view(self, tenant_id: str, record: Any) -> dict[str, Any]:
        reason = reason_of(record)
        await self.index.observe(tenant_id, record.execution_id, record.status.value, reason)
        view: dict[str, Any] = {
            "id": record.execution_id,
            "agent_id": record.agent_id,
            "agent_version": record.agent_version,
            "principal_id": record.principal_id,
            "status": record.status.value,
            "reason": reason,
            "started_at": _iso(record.started_at),
            "deadline_at": _iso(record.deadline_at),
            "pending": [pending_view(p) for p in record.pending],
            "usage": record.usage(),
        }
        if record.error and not record.status.terminal:
            view["error"] = record.error
        if self.ledger is not None:
            exposure = await self.ledger.exposure(tenant_id, record.execution_id)
            view["charges"] = {
                "charged": str(exposure.charged),
                "held": str(exposure.held),
                "pending": str(exposure.pending),
                "at_most": str(exposure.at_most),
            }
        return view

    # --- steering ------------------------------------------------------------------------

    async def cancel(self, identity: Identity, execution_id: str) -> dict[str, Any]:
        row = await self._visible(identity, execution_id)
        if row.principal_id != identity.principal_id:
            require(identity, "cancel")  # someone else's run: operators only
        engine = await self._reader(identity.tenant_id, row.agent_id, row.agent_version)
        record = await engine.cancel(execution_id)
        return await self._view(identity.tenant_id, record)

    async def approve(
        self,
        identity: Identity,
        execution_id: str,
        instance: str,
        *,
        decision: str,
        payload_hash: str,
        role: str | None = None,
    ) -> dict[str, Any]:
        """Decide an approval. The caller needs the platform's `approve` permission and
        one of the approval's own approver roles; the token never leaves the gateway."""
        from agent_engine.errors import SignalRejected

        require(identity, "approve")
        engine, record = await self._record(identity, execution_id)
        entry = _pending(record, instance, "approval")
        held = identity.approver_roles & set(entry.get("approver_roles") or [])
        if role is not None:
            if role not in held:
                raise NotAuthorized(f"you don't hold the role '{role}' for this approval")
            held = {role}
        if not held:
            raise NotAuthorized(
                "deciding this approval needs one of these roles: "
                + ", ".join(entry.get("approver_roles") or [])
            )
        if decision not in ("approved", "rejected"):
            raise SignalRejected("decision must be 'approved' or 'rejected'")
        try:
            record = await engine.approve(
                execution_id,
                instance,
                token=entry["token"],
                decision=decision,
                approver=identity.principal_id,
                role=min(held),
                payload_hash=payload_hash,
            )
        except TimeoutError:  # decided, still running: answer 202
            return await self._settle(identity.tenant_id, engine, execution_id)
        return await self._view(identity.tenant_id, record)

    async def signal(
        self,
        identity: Identity,
        execution_id: str,
        instance: str,
        *,
        signal: str,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Deliver a wait's signal: the run's caller, or an operator."""
        row = await self._visible(identity, execution_id)
        if row.principal_id != identity.principal_id:
            require(identity, "approve")
        engine, record = await self._record(identity, execution_id)
        entry = _pending(record, instance, "wait")
        try:
            record = await engine.signal(
                execution_id, instance, token=entry["token"], signal=signal, payload=payload
            )
        except TimeoutError:
            return await self._settle(identity.tenant_id, engine, execution_id)
        return await self._view(identity.tenant_id, record)

    # --- list_runs -----------------------------------------------------------------------

    async def list(
        self,
        identity: Identity,
        *,
        agent_id: str | None = None,
        status: str | None = None,
        limit: int = 50,
        cursor: str | None = None,
    ) -> dict[str, Any]:
        """The caller's own runs; everyone's for those who may see all runs."""
        require(identity, "run")
        mine = not identity.roles & set(ALLOWED["see_all_runs"])
        if identity.agents is not None and agent_id is not None and agent_id not in identity.agents:
            return {"runs": [], "next": None}
        rows, after = await self.index.search(
            identity.tenant_id,
            principal_id=identity.principal_id if mine else None,
            agent_id=agent_id,
            agent_ids=list(identity.agents) if identity.agents is not None else None,
            status=status,
            limit=limit,
            cursor=cursor,
        )
        await self._refresh(identity.tenant_id, rows)
        rows = [await self.index.get(identity.tenant_id, r.execution_id) or r for r in rows]
        if status is not None:
            rows = [r for r in rows if r.status == status]
        return {"runs": [r.public() for r in rows], "next": after}

    async def approvals(self, identity: Identity, limit: int = 100) -> list[dict[str, Any]]:
        """The approvals waiting on this caller (ADR 0013 §7, #169): in the tenant's
        paused runs, each one an approver role of theirs can decide. Each shows the exact
        action (its payload) and the hash a decision must name; never its token."""
        require(identity, "approve")
        if not identity.approver_roles:
            return []
        rows = []
        # The index learns a run is waiting only when someone looks at it, so read every
        # unfinished run: its own record says what it waits on.
        for status in ("waiting", "running"):
            found, _ = await self.index.search(
                identity.tenant_id,
                principal_id=None,  # approvers decide for anyone's run (approve: see_all)
                agent_id=None,
                agent_ids=list(identity.agents) if identity.agents is not None else None,
                status=status,
                limit=limit,
                cursor=None,
            )
            rows.extend(found)
        inbox = []
        for row in rows:
            try:
                record = await self._current(identity.tenant_id, row)
            except Exception:  # one run that can't be read mustn't empty the inbox
                log.warning("approvals: run %s couldn't be read", row.execution_id, exc_info=True)
                continue
            for entry in record.pending:
                roles = set(entry.get("approver_roles") or [])
                if entry.get("kind") != "approval" or not identity.approver_roles & roles:
                    continue
                inbox.append(
                    {
                        "run_id": record.execution_id,
                        "agent_id": record.agent_id,
                        "agent_version": record.agent_version,
                        "requested_by": record.principal_id,
                        "started_at": _iso(record.started_at),
                        **pending_view(entry),
                    }
                )
        return inbox

    async def _refresh(self, tenant_id: str, rows: list[Any]) -> None:
        """Rows from before #239 only hold the last state seen: ask those runs themselves.
        Later runs keep their row's status current as they save their state."""
        from agent_engine.errors import ExecutionNotFound, SignalRejected

        semaphore = asyncio.Semaphore(8)

        async def one(row: Any) -> None:
            async with semaphore:
                try:
                    engine = await self._reader(tenant_id, row.agent_id, row.agent_version)
                    record = await engine.get(row.execution_id)
                except (ExecutionNotFound, SignalRejected, AgentNotFound):
                    return
                await self.index.observe(
                    tenant_id, row.execution_id, record.status.value, reason_of(record)
                )

        await asyncio.gather(
            *(
                one(r)
                for r in rows
                if r.state is None and r.status not in ("succeeded", "failed", "cancelled")
            )
        )


def _pending(record: Any, instance: str, kind: str) -> dict[str, Any]:
    from agent_engine.errors import SignalRejected

    entry = next((p for p in record.pending if p.get("instance") == instance), None)
    if not entry or entry.get("kind") != kind:
        raise SignalRejected(f"the run has no pending {kind} '{instance}'")
    return entry
