from datetime import UTC, datetime, timedelta
from decimal import Decimal

from zerolag.accounts.models import User
from zerolag.config import Settings
from zerolag.proxy import tokens
from zerolag.proxy.limits import effective_cap, requests_last_minute, spent_today
from zerolag.proxy.metering import UsageEvent


def _event(owner_id, token_id, created_at, cost="1", agent_id=None):
    return UsageEvent(
        owner_id=owner_id,
        agent_id=agent_id,
        token_id=token_id,
        model_id="anthropic/claude-sonnet-5-5",
        cost_usd=Decimal(cost),
        status_code=200,
        latency_ms=1,
        streamed=False,
        created_at=created_at,
    )


async def _setup(s, email="l@example.com"):
    user = User(email=email, password_hash="x")
    s.add(user)
    await s.flush()
    _, token = await tokens.issue_token(s, user.id, "agent", "t", agent_id="agt_1")
    return user, token


async def test_spent_today_utc_boundary(app):
    now = datetime(2026, 11, 27, 12, 0, tzinfo=UTC)
    async with app.state.sessionmaker() as s:
        user, token = await _setup(s)
        s.add_all(
            [
                _event(user.id, token.id, datetime(2026, 11, 26, 23, 59, tzinfo=UTC), "1"),
                _event(user.id, token.id, datetime(2026, 11, 27, 0, 1, tzinfo=UTC), "2"),
                _event(user.id, token.id, datetime(2026, 11, 28, 0, 0, tzinfo=UTC), "4"),
            ]
        )
        await s.commit()
        assert await spent_today(s, user.id, now) == Decimal("2.000000")


async def test_spent_today_empty_and_per_owner(app):
    now = datetime(2026, 11, 27, 12, 0, tzinfo=UTC)
    async with app.state.sessionmaker() as s:
        user, _token = await _setup(s)
        other, other_token = await _setup(s, "o@example.com")
        s.add(_event(other.id, other_token.id, now, "3"))
        await s.commit()
        zero = await spent_today(s, user.id, now)
        assert zero == Decimal("0.000000") and str(zero) == "0.000000"


async def test_requests_last_minute(app):
    now = datetime(2026, 11, 27, 12, 0, tzinfo=UTC)
    async with app.state.sessionmaker() as s:
        user, token = await _setup(s)
        s.add_all(
            [
                _event(user.id, token.id, now - timedelta(seconds=10), agent_id="agt_1"),
                _event(user.id, token.id, now - timedelta(seconds=59), agent_id="agt_1"),
                _event(user.id, token.id, now - timedelta(seconds=60), agent_id="agt_1"),
                _event(user.id, token.id, now - timedelta(seconds=5), agent_id="agt_2"),
            ]
        )
        await s.commit()
        assert await requests_last_minute(s, "agt_1", now) == 2


async def test_requests_last_minute_counts_only_agent_purpose_tokens(app):
    now = datetime(2026, 11, 27, 12, 0, tzinfo=UTC)
    async with app.state.sessionmaker() as s:
        user, agent_token = await _setup(s)
        _, preview = await tokens.issue_token(s, user.id, "preview", "t", agent_id="agt_1")
        s.add_all(
            [
                _event(user.id, agent_token.id, now - timedelta(seconds=10), agent_id="agt_1"),
                _event(user.id, preview.id, now - timedelta(seconds=10), agent_id="agt_1"),
                _event(user.id, preview.id, now - timedelta(seconds=11), agent_id="agt_1"),
            ]
        )
        await s.commit()
        assert await requests_last_minute(s, "agt_1", now) == 1


def test_effective_cap(settings: Settings):
    assert effective_cap(
        User(email="a", password_hash="x", daily_cap_usd=Decimal("1.50")), settings
    ) == Decimal("1.50")
    assert effective_cap(User(email="a", password_hash="x"), settings) == Decimal("5.00")


async def test_spent_today_sums_model_and_tool_spend(app):
    from zerolag.tools.models import ToolEvent

    now = datetime(2026, 11, 27, 12, 0, tzinfo=UTC)
    async with app.state.sessionmaker() as s:
        user, token = await _setup(s)
        other, other_token = await _setup(s, "o@example.com")
        s.add(_event(user.id, token.id, now, "0.5"))

        def tool(owner, tok, cost, at=now, status="ok"):
            return ToolEvent(
                owner_id=owner,
                token_id=tok,
                tool="web_search",
                status=status,
                cost_usd=Decimal(cost),
                latency_ms=1,
                created_at=at,
            )

        s.add_all(
            [
                tool(user.id, token.id, "0.008"),
                tool(user.id, token.id, "0.008"),
                tool(user.id, token.id, "7", at=now - timedelta(days=1)),  # yesterday
                tool(other.id, other_token.id, "9"),  # someone else's
            ]
        )
        await s.commit()
        assert await spent_today(s, user.id, now) == Decimal("0.516000")
