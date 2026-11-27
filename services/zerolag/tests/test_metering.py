from decimal import Decimal
from pathlib import Path

from sqlalchemy import select

from zerolag.accounts.models import User
from zerolag.config import REPO_ROOT
from zerolag.models_catalog.catalog import Catalog
from zerolag.proxy import tokens
from zerolag.proxy.metering import UsageEvent, cost_usd, record
from zerolag.proxy.sse import Usage

CATALOG = Catalog.load(Path(REPO_ROOT / "config" / "models.yaml"))
SONNET = CATALOG.get("anthropic/claude-sonnet-5-5")
HAIKU = CATALOG.get("anthropic/claude-haiku-5-5")


def test_cost_sonnet_basic():
    assert cost_usd(SONNET, Usage(input_tokens=1_000_000, output_tokens=100_000)) == Decimal(
        "3.000000"
    )


def test_cost_cache_writes_and_reads():
    assert cost_usd(SONNET, Usage(cache_write_5m_tokens=1_000_000)) == Decimal("2.500000")
    assert cost_usd(SONNET, Usage(cache_write_1h_tokens=1_000_000)) == Decimal("4.000000")
    assert cost_usd(SONNET, Usage(cache_read_tokens=1_000_000)) == Decimal("0.100000")


def test_cost_haiku_long_context():
    assert cost_usd(HAIKU, Usage(input_tokens=150_000, output_tokens=10_000)) == Decimal("0.100000")
    assert cost_usd(HAIKU, Usage(input_tokens=50_000, output_tokens=10_000)) == Decimal("0.010000")


def test_cost_long_context_cache_read():
    sol = CATALOG.get("openai/gpt-6.2-sol")
    u = Usage(input_tokens=300_000, cache_read_tokens=100_000, output_tokens=1_000)
    assert cost_usd(sol, u) == Decimal("1.235000")


def test_cost_fee_multiplier():
    u = Usage(input_tokens=1_000_000)
    assert cost_usd(SONNET, u, fee_multiplier=Decimal("1.06")) == Decimal("2.120000")


def test_usage_from_anthropic_split_cache():
    u = Usage.from_anthropic(
        {
            "input_tokens": 5,
            "cache_creation_input_tokens": 30,
            "cache_creation": {"ephemeral_5m_input_tokens": 10, "ephemeral_1h_input_tokens": 20},
            "cache_read_input_tokens": 7,
            "output_tokens": 3,
        }
    )
    assert u == Usage(5, 3, 7, 10, 20)


def test_usage_from_anthropic_unsplit_cache_counts_as_5m():
    u = Usage.from_anthropic({"cache_creation_input_tokens": 30})
    assert u == Usage(cache_write_5m_tokens=30)


async def test_record_persists_event(app):
    async with app.state.sessionmaker() as s:
        user = User(email="m@example.com", password_hash="x")
        s.add(user)
        await s.flush()
        _, token = await tokens.issue_token(s, user.id, "agent", "t", agent_id="agt_1")
        ev = await record(
            s,
            token=token,
            model=SONNET,
            usage=Usage(input_tokens=1_000_000),
            status_code=200,
            latency_ms=12,
            streamed=True,
        )
        await s.commit()
        row = await s.scalar(select(UsageEvent))
        assert row.id == ev.id and row.id.startswith("use_")
        assert row.owner_id == user.id and row.agent_id == "agt_1" and row.token_id == token.id
        assert row.model_id == SONNET.id
        assert row.cost_usd == Decimal("2.000000")
        assert row.streamed is True and row.created_at is not None
