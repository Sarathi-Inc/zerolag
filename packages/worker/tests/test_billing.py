"""Runs priced by the rate card and held on the ledger (ADR 0011 §3-4, #127).

Acceptance #20: parallel branches can't overspend the run's budget. Acceptance #34:
concurrent operations can't exceed what's reserved, and the in-flight exposure is
bounded by the holds. The ledger tests need AGENT_BUILDER_DATABASE_URL.
"""

import os
import uuid
from decimal import Decimal

import pytest
import pytest_asyncio
from worker_support import running, spec_of

from agent_engine import FakeConnectors, FakeModels, RunContext, RunStatus, StepResult
from agent_engine.errors import SpecNotValid
from agent_engine.rates import RateCard
from agent_worker import TemporalEngine
from agent_worker.models import ModelCallFailed

DATABASE_URL = os.environ.get("AGENT_BUILDER_DATABASE_URL")
needs_db = pytest.mark.skipif(not DATABASE_URL, reason="set AGENT_BUILDER_DATABASE_URL")

CARD = RateCard.parse(
    {
        "version": "test-2026-11-20",
        "models": [
            {
                "provider": "example_provider",
                "model_id": "example-small-2026-01-01",
                "input_per_1k": 1.0,
                "output_per_1k": 2.0,
            },
            {
                "provider": "example_provider",
                "model_id": "example-medium-2026-01-01",
                "input_per_1k": 1.0,
                "output_per_1k": 2.0,
            },
        ],
        "connectors": {"default_per_call": 0.01, "per_call": {"crm": 2, "billing": 2}},
    }
)


# --- the run's own budget (no ledger needed) -------------------------------------------------


async def test_parallel_branches_cannot_overspend_the_execution_budget(env):
    """Acceptance #20. account-brief's two parallel connector branches cost 2 credits
    each on this card; its budget is 3. One branch holds 2, so the other can't start."""
    connectors = FakeConnectors(
        {"get_account": {"name": "Acme", "owner": "u_1"}, "list_invoices": {"invoices": []}}
    )
    models = FakeModels({"summarise": {"brief": "Acme is a new account."}})
    async with running(
        env, spec_of("account-brief"), models=models, connectors=connectors
    ) as engine:
        engine.rate_card = CARD
        run = await engine.start({"account_id": "a_1"})
    # The refused branch fails the parallel node, and the spec's own route for that
    # answers "unavailable": the run ends normally, without the second call.
    assert run.status is RunStatus.SUCCEEDED
    assert run.output["brief"] == "Account data is temporarily unavailable."
    assert run.journal["gather"]["error"]["code"] == "budget_exceeded"
    assert "max_cost_credits" in run.journal["gather"]["error"]["message"]
    # The second branch was refused before it started; the first was cancelled with its
    # failed parallel node, before or after its call. Never both: never over budget.
    called = connectors.calls_for("get_account") + connectors.calls_for("list_invoices")
    assert len(called) <= 1
    admitted = next(e for e in run.trace if e["event"] == "admitted")
    assert admitted["rates_version"] == "test-2026-11-20"


async def test_a_spec_with_an_unpriced_model_is_refused(env):
    unpriced = RateCard.parse({"version": "v", "models": []})
    with pytest.raises(SpecNotValid, match="no price for example_provider"):
        TemporalEngine(env.client, spec_of("support-triage"), rate_card=unpriced)


# --- the ledger ------------------------------------------------------------------------------


class PricedModels:
    """A model executor that answers like ProxyModels: cost from the call's prices."""

    def __init__(self, answer=None, failure=None):
        self.answer = answer or {"category": "billing", "urgent": True}  # files a ticket
        self.failure = failure
        self.calls = []

    def run(self, call):
        self.calls.append(call)
        if self.failure is not None:
            raise self.failure
        from agent_engine.rates import model_cost

        usage = {"input_tokens": 100, "output_tokens": 10}
        return StepResult(
            self.answer,
            cost_credits=model_cost(dict(call.billing), 100, 10),
            tokens=110,
            event_id=f"chatcmpl-{call.attempt}",
            usage=usage,
        )


@pytest_asyncio.fixture
async def ledger():
    from platform_db import Database, connect, migrate
    from platform_db.ledger import Ledger

    schema = f"test_{uuid.uuid4().hex[:12]}"
    await migrate(DATABASE_URL, schema=schema)
    db = await Database.connect(DATABASE_URL, schema=schema, role="agent_builder_app")
    ledger = Ledger(db)
    ledger.schema = schema
    ledger.tenant = await db.create_tenant("Acme")
    yield ledger
    await db.close()
    conn = await connect(DATABASE_URL)
    try:
        await conn.execute(f'DROP SCHEMA "{schema}" CASCADE')
    finally:
        await conn.close()


async def triage(env, ledger, models, *, retries=False):
    spec = spec_of("support-triage")
    connectors = FakeConnectors({"file_ticket": {"ticket_id": "T-1"}})
    context = RunContext(ledger.tenant, "alice")
    async with running(
        env, spec, context=context, models=models, connectors=connectors, ledger=ledger
    ) as engine:
        engine.rate_card = CARD
        run = await engine.start(
            {"message": "I was charged twice.", "customer_email": "ana@example.com"}
        )
    return run, connectors


@needs_db
async def test_a_run_holds_then_settles_each_call_at_its_actual_cost(env, ledger):
    await ledger.grant(ledger.tenant, 10, reason="test credits")
    run, _ = await triage(env, ledger, PricedModels())
    assert run.status is RunStatus.SUCCEEDED, run.error
    entries = [e for e in await ledger.entries(ledger.tenant, execution_id=run.execution_id)]
    usage = [e for e in entries if e["kind"] == "usage"]
    # The model call at its actual cost (100 in, 10 out at 1 and 2 per 1k = 0.12), and
    # the connector call at its per-call price (0.01). Each traces to its run (#33).
    assert sorted(e["credits"] for e in usage) == [Decimal("-0.12"), Decimal("-0.01")]
    assert {e["node_id"] for e in usage} == {"classify", "file_ticket"}
    assert all(e["agent_id"] == "support-triage" for e in usage)
    balance = await ledger.balance(ledger.tenant)
    assert balance.balance == Decimal("9.87") and balance.held == 0  # holds released
    assert run.journal["classify"]["cost_credits"] == pytest.approx(0.12)


@needs_db
async def test_an_account_that_cant_cover_a_call_never_sends_it(env, ledger):
    """Acceptance #34: nothing starts without its hold."""
    await ledger.grant(ledger.tenant, Decimal("0.05"), reason="nearly nothing")
    models = PricedModels()
    run, connectors = await triage(env, ledger, models)
    assert run.status is RunStatus.FAILED and run.error["code"] == "budget_exceeded"
    assert models.calls == [] and connectors.calls_for("file_ticket") == []
    balance = await ledger.balance(ledger.tenant)
    assert balance.balance == Decimal("0.05") and balance.held == 0


@needs_db
async def test_an_unknown_outcome_keeps_the_full_hold_pending(env, ledger):
    """The in-flight exposure (#34) is the hold: never released as zero (#32)."""
    await ledger.grant(ledger.tenant, 10, reason="test credits")
    timeout = ModelCallFailed("model_provider_error", "timed out", charged="unknown")
    run, _ = await triage(env, ledger, PricedModels(failure=timeout))
    assert run.status is RunStatus.FAILED
    balance = await ledger.balance(ledger.tenant)
    # Three attempts (the spec retries model_provider_error), each still held in full.
    assert balance.balance == 10 and balance.held > 0
    async with ledger.db.tenant(ledger.tenant) as conn:
        statuses = [r["status"] for r in await conn.fetch("SELECT status FROM reservations")]
    assert statuses and set(statuses) == {"pending"}


@needs_db
async def test_a_failure_the_provider_charged_for_is_charged(env, ledger):
    await ledger.grant(ledger.tenant, 10, reason="test credits")
    charged = ModelCallFailed(
        "invalid_input",
        "the answer didn't fit",
        charged="yes",
        usage={"input_tokens": 100, "output_tokens": 10},
    )
    run, _ = await triage(env, ledger, PricedModels(failure=charged))
    assert run.status is RunStatus.FAILED
    balance = await ledger.balance(ledger.tenant)
    assert balance.balance == Decimal("9.88") and balance.held == 0


@needs_db
async def test_a_refused_call_releases_its_hold(env, ledger):
    await ledger.grant(ledger.tenant, 10, reason="test credits")
    refused = ModelCallFailed("invalid_input", "not this model", charged="no")
    run, _ = await triage(env, ledger, PricedModels(failure=refused))
    assert run.status is RunStatus.FAILED
    balance = await ledger.balance(ledger.tenant)
    assert balance.balance == 10 and balance.held == 0


@needs_db
async def test_a_providers_shared_limit_refuses_a_call_as_rate_limited(env, ledger):
    """#129: another worker holds the provider's only slot, so this run's call is refused
    with a retry-after, before anything is held or sent, and the spec's retries apply."""
    from platform_db import Database
    from platform_db.limits import ProviderLimits

    operator = await Database.connect(DATABASE_URL, schema=ledger.schema)
    try:
        await ProviderLimits(operator).set("example_provider", max_concurrent=1)
    finally:
        await operator.close()
    limits = ProviderLimits(ledger.db)
    elsewhere = await limits.acquire("example_provider")  # another worker's call
    await ledger.grant(ledger.tenant, 10, reason="test credits")
    models = PricedModels()
    spec = spec_of("support-triage")
    connectors = FakeConnectors({"file_ticket": {"ticket_id": "T-1"}})
    async with running(
        env,
        spec,
        context=RunContext(ledger.tenant, "alice"),
        models=models,
        connectors=connectors,
        ledger=ledger,
        limits=limits,
    ) as engine:
        engine.rate_card = CARD
        run = await engine.start({"message": "Help.", "customer_email": "ana@example.com"})
    assert run.status is RunStatus.FAILED and run.error["code"] == "rate_limited"
    assert models.calls == []
    assert (await ledger.balance(ledger.tenant)).held == 0  # nothing was held
    await limits.release(elsewhere)
