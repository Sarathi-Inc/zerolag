from datetime import UTC, datetime, timedelta
from decimal import Decimal

from zerolag.accounts.models import User
from zerolag.config import Settings
from zerolag.proxy import tokens
from zerolag.proxy.limits import (
    LIMIT_HEADER,
    Refusal,
    agent_cap,
    agent_spent_today,
    effective_cap,
    is_limit_refusal,
    limit_code,
    limit_refusal,
    renews_in,
    requests_last_minute,
    spend_refusal,
    spent_this_month,
    spent_today,
    studio_sentence,
    with_contact,
)
from zerolag.proxy.metering import UsageEvent
from zerolag.tools.models import ToolEvent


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


async def _setup(s, email="l@example.com", purpose="agent"):
    user = User(email=email, password_hash="x")
    s.add(user)
    await s.flush()
    _, token = await tokens.issue_token(s, user.id, purpose, "t", agent_id="agt_1")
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


async def test_requests_last_minute_counts_one_persons_own(app):
    """A shared AI employee's model requests count per person: another person's runs on the
    same agent never push the owner's into the per-minute limit."""
    now = datetime(2026, 11, 27, 12, 0, tzinfo=UTC)
    async with app.state.sessionmaker() as s:
        priya, mine = await _setup(s)
        rahul, theirs = await _setup(s, "r@example.com")
        s.add_all(
            [
                _event(priya.id, mine.id, now - timedelta(seconds=10), agent_id="agt_1"),
                _event(rahul.id, theirs.id, now - timedelta(seconds=10), agent_id="agt_1"),
                _event(rahul.id, theirs.id, now - timedelta(seconds=20), agent_id="agt_1"),
            ]
        )
        await s.commit()
        assert await requests_last_minute(s, "agt_1", now, owner_id=priya.id) == 1
        assert await requests_last_minute(s, "agt_1", now, owner_id=rahul.id) == 2


def test_effective_cap(settings: Settings):
    assert effective_cap(
        User(email="a", password_hash="x", daily_cap_usd=Decimal("1.50")), settings
    ) == Decimal("1.50")
    assert effective_cap(User(email="a", password_hash="x"), settings) == Decimal("20.00")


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


def test_agent_cap_rounds_to_cents():
    assert agent_cap(Decimal("5.00"), Settings(_env_file=None)) == Decimal("3.00")
    s = Settings(_env_file=None, agent_share_of_cap=Decimal("0.333"))
    assert agent_cap(Decimal("1.00"), s) == Decimal("0.33")


async def test_agent_spent_today_counts_only_agent_tokens(app):
    now = datetime(2026, 11, 27, 12, 0, tzinfo=UTC)
    async with app.state.sessionmaker() as s:
        user, agent_token = await _setup(s)
        _, preview = await tokens.issue_token(s, user.id, "preview", "t", agent_id="agt_1")
        _, builder = await tokens.issue_token(s, user.id, "builder", "t")
        s.add_all(
            [
                _event(user.id, agent_token.id, now, "1", agent_id="agt_1"),
                _event(user.id, preview.id, now, "2", agent_id="agt_1"),
                _event(user.id, builder.id, now, "4"),
                ToolEvent(
                    owner_id=user.id,
                    agent_id="agt_1",
                    token_id=agent_token.id,
                    tool="web_search",
                    status="ok",
                    cost_usd=Decimal("0.5"),
                    latency_ms=1,
                    created_at=now,
                ),
            ]
        )
        await s.commit()
        assert await agent_spent_today(s, user.id, now) == Decimal("1.500000")
        assert await spent_today(s, user.id, now) == Decimal("7.500000")


async def test_spend_refusal_order(app):
    now = datetime(2026, 11, 27, 12, 0, tzinfo=UTC)
    settings = Settings(_env_file=None, default_daily_cap_usd=Decimal("5.00"))
    async with app.state.sessionmaker() as s:
        user, agent_token = await _setup(s)
        _, builder = await tokens.issue_token(s, user.id, "builder", "t")
        s.add(_event(user.id, agent_token.id, now, "3", agent_id="agt_1"))
        await s.commit()
        share = await spend_refusal(s, agent_token, user, settings, now)
        assert share == Refusal(
            code="agent_share_limit",
            sentence="Deployed agents have used their share of today's limit ($3.00). "
            "It renews at 00:00 UTC on 28 Nov (in 12 h 0 m).",
            resets_at=datetime(2026, 11, 28, tzinfo=UTC),
        )
        assert await spend_refusal(s, builder, user, settings, now) is None
        s.add(_event(user.id, builder.id, now, "2"))
        await s.commit()
        total = await spend_refusal(s, agent_token, user, settings, now)
        assert total is not None and total.code == "daily_limit"
        assert total.sentence == (
            "You've reached your daily spending limit of $5.00. "
            "It renews at 00:00 UTC on 28 Nov (in 12 h 0 m)."
        )
        assert await spend_refusal(s, builder, user, settings, now) == total


# --- renewal times, the monthly limit and the contact ------------------------------------------

NOW = datetime(2026, 12, 15, 20, 48, tzinfo=UTC)
CONTACT = "boss@x.io"


def _limits(**kw) -> Settings:
    return Settings(_env_file=None, **kw)


async def _spend(s, user, token, cost, at=NOW):
    s.add(_event(user.id, token.id, at, cost))
    await s.commit()


async def test_daily_refusal_says_when(app):
    async with app.state.sessionmaker() as s:
        user, token = await _setup(s)
        await _spend(s, user, token, "20")
        r = await limit_refusal(s, user, _limits(), NOW)
    assert r is not None and r.code == "daily_limit"
    assert r.sentence == (
        "You've reached your daily spending limit of $20.00. "
        "It renews at 00:00 UTC on 16 Dec (in 3 h 12 m)."
    )
    assert r.resets_at == datetime(2026, 12, 16, tzinfo=UTC)


async def test_under_the_daily_limit_is_none(app):
    async with app.state.sessionmaker() as s:
        user, token = await _setup(s)
        await _spend(s, user, token, "19.99")
        assert await limit_refusal(s, user, _limits(), NOW) is None


async def test_zero_cap_refuses_at_once(app):
    async with app.state.sessionmaker() as s:
        user, _token = await _setup(s)
        user.daily_cap_usd = Decimal(0)
        await s.commit()
        r = await limit_refusal(s, user, _limits(), NOW)
    assert r is not None and r.code == "daily_limit"
    assert r.sentence.startswith("You've reached your daily spending limit of $0.00.")


async def test_spent_this_month_from_the_first(app):
    async with app.state.sessionmaker() as s:
        user, token = await _setup(s)
        await _spend(s, user, token, "50", datetime(2026, 11, 30, 23, 59, tzinfo=UTC))
        await _spend(s, user, token, "10", datetime(2026, 12, 1, 0, 0, tzinfo=UTC))
        s.add(
            ToolEvent(
                owner_id=user.id,
                token_id=token.id,
                tool="web_search",
                status="ok",
                cost_usd=Decimal("0.5"),
                latency_ms=1,
                created_at=datetime(2026, 12, 2, tzinfo=UTC),
            )
        )
        await _spend(s, user, token, "7", datetime(2027, 1, 1, tzinfo=UTC))  # next month
        assert await spent_this_month(s, user.id, NOW) == Decimal("10.500000")


async def test_monthly_counts_this_month_only(app):
    async with app.state.sessionmaker() as s:
        user, token = await _setup(s)
        user.monthly_cap_usd = Decimal(15)
        await _spend(s, user, token, "50", datetime(2026, 11, 30, 12, tzinfo=UTC))
        await _spend(s, user, token, "10", datetime(2026, 12, 2, 12, tzinfo=UTC))
        assert await limit_refusal(s, user, _limits(), NOW) is None
        await _spend(s, user, token, "6", datetime(2026, 12, 15, 1, tzinfo=UTC))
        r = await limit_refusal(s, user, _limits(), NOW)
    assert r is not None and r.code == "monthly_limit"
    assert r.resets_at == datetime(2027, 1, 1, tzinfo=UTC)
    assert r.sentence == (
        "You've reached your monthly spending limit of $15.00. "
        "It renews at 00:00 UTC on 1 Jan (in 16 d 3 h)."
    )


async def test_monthly_default_from_settings(app):
    async with app.state.sessionmaker() as s:
        user, token = await _setup(s)
        await _spend(s, user, token, "5", datetime(2026, 12, 3, tzinfo=UTC))
        r = await limit_refusal(s, user, _limits(default_monthly_cap_usd=Decimal(5)), NOW)
    assert r is not None and r.code == "monthly_limit"


async def test_no_monthly_limit_by_default(app):
    async with app.state.sessionmaker() as s:
        user, token = await _setup(s)
        user.daily_cap_usd = Decimal(1000)
        for day in range(1, 15):
            await _spend(s, user, token, "500", datetime(2026, 12, day, tzinfo=UTC))
        assert await limit_refusal(s, user, _limits(), NOW) is None


async def test_daily_comes_before_monthly(app):
    async with app.state.sessionmaker() as s:
        user, token = await _setup(s)
        user.monthly_cap_usd = Decimal(1)
        await _spend(s, user, token, "25")
        r = await limit_refusal(s, user, _limits(), NOW)
    assert r is not None and r.code == "daily_limit"


async def test_disabled_comes_first(app):
    async with app.state.sessionmaker() as s:
        user, token = await _setup(s)
        user.disabled_at = NOW
        await _spend(s, user, token, "25")
        r = await limit_refusal(s, user, _limits(admin_emails=CONTACT), NOW)
        assert r == Refusal(
            code="account_disabled", sentence="This account is disabled.", resets_at=None
        )
        # spend_refusal too, for any token
        assert await spend_refusal(s, token, user, _limits(), NOW) == r


def test_renews_in():
    at = datetime(2026, 12, 16, tzinfo=UTC)
    assert renews_in(at, at - timedelta(days=2, hours=5, minutes=59)) == "2 d 5 h"
    assert renews_in(at, at - timedelta(days=1)) == "1 d 0 h"
    assert renews_in(at, at - timedelta(hours=3, minutes=12, seconds=30)) == "3 h 12 m"
    assert renews_in(at, at - timedelta(hours=1)) == "1 h 0 m"
    assert renews_in(at, at - timedelta(minutes=59, seconds=59)) == "59 m"
    assert renews_in(at, at - timedelta(seconds=20)) == "1 m"
    assert renews_in(at, at) == "1 m"


def test_with_contact():
    boss = _limits(admin_emails=CONTACT)
    assert with_contact("X.", "daily_limit", boss) == "X. To raise it, contact boss@x.io."
    assert with_contact("X.", "monthly_limit", boss) == "X. To raise it, contact boss@x.io."
    assert with_contact("X.", "agent_share_limit", boss) == "X. To raise it, contact boss@x.io."
    assert with_contact("X.", "account_disabled", boss) == (
        "This account is disabled. Contact boss@x.io."
    )
    assert with_contact("X.", "daily_limit", _limits()) == "X."
    assert with_contact("X.", "account_disabled", _limits()) == "This account is disabled."


def test_is_limit_refusal():
    for text in (
        "You've reached your daily spending limit of $20.00. It renews at …",
        "You've reached your monthly spending limit of $300.00. It renews at …",
        "Deployed agents have used their share of today's limit ($12.00). It renews …",
        "This account is disabled.",
        "This account is disabled. Contact boss@x.io.",
        # sentences stored before the admin page
        "Daily spend limit of $5.00 reached. It resets at midnight UTC.",
        "Today's spend limit for deployed agents ($2.50) is used up.",
        "You've reached today's spend limit of $5.00.",
    ):
        assert is_limit_refusal(text)
    for text in (None, "", "Something went wrong.", "Too many requests for this agent."):
        assert not is_limit_refusal(text)


def test_limit_code_and_studio_sentence():
    daily = "You've reached your daily spending limit of $1.00. It renews at …"
    assert limit_code(daily) == "daily_limit"
    assert limit_code("You've reached your monthly spending limit of $1.00.") == "monthly_limit"
    assert limit_code("Deployed agents have used their share of today's limit ($1.00).") == (
        "agent_share_limit"
    )
    assert limit_code("This account is disabled.") == "account_disabled"
    assert limit_code("Daily spend limit of $5.00 reached.") == "daily_limit"
    assert limit_code("You've reached today's spend limit of $5.00.") == "daily_limit"
    assert limit_code("Today's spend limit for deployed agents ($2.50).") == "agent_share_limit"
    assert limit_code("The page didn't load.") is None and limit_code(None) is None
    boss = _limits(admin_emails=CONTACT)
    assert studio_sentence(daily, boss) == f"{daily} To raise it, contact {CONTACT}."
    assert studio_sentence("This account is disabled.", boss) == (
        f"This account is disabled. Contact {CONTACT}."
    )
    assert studio_sentence("The page didn't load.", boss) == "The page didn't load."
    assert studio_sentence(daily, _limits()) == daily


def test_disabled_sentence_shares_the_prefix():
    from zerolag.accounts.admin import disabled_sentence

    assert is_limit_refusal(disabled_sentence(_limits(admin_emails=CONTACT)))
    assert is_limit_refusal(disabled_sentence(_limits()))


# --- the gateways, the builder and /api/usage/today -------------------------------------------


async def test_gateway_429_has_code_and_no_contact(app, client, monkeypatch):
    monkeypatch.setattr(
        app.state, "settings", app.state.settings.model_copy(update={"admin_emails": CONTACT})
    )
    async with app.state.sessionmaker() as s:
        user = User(email="gw@example.com", password_hash="x")
        s.add(user)
        await s.flush()
        plaintext, token = await tokens.issue_token(s, user.id, "agent", "t", agent_id="agt_1")
        await _spend(s, user, token, "20", datetime.now(UTC))
    r = await client.post(
        "/proxy/anthropic/v1/messages",
        json={
            "model": "claude-sonnet-5-5",
            "max_tokens": 10,
            "messages": [{"role": "user", "content": "hi"}],
        },
        headers={"x-api-key": plaintext},
    )
    assert r.status_code == 429
    assert r.headers[LIMIT_HEADER] == "daily_limit"
    assert r.headers["x-should-retry"] == "false"
    assert r.json()["error"]["message"].startswith(
        "You've reached your daily spending limit of $20.00. It renews at 00:00 UTC on "
    )
    assert CONTACT not in r.text


async def test_tool_gateway_refusal_has_code_and_no_contact(app, client, monkeypatch):
    monkeypatch.setattr(
        app.state, "settings", app.state.settings.model_copy(update={"admin_emails": CONTACT})
    )
    async with app.state.sessionmaker() as s:
        user = User(email="tg@example.com", password_hash="x")
        s.add(user)
        await s.flush()
        plaintext, token = await tokens.issue_token(s, user.id, "dev", "t")
        await _spend(s, user, token, "20", datetime.now(UTC))
    r = await client.post("/tools/datetime_now", headers={"Authorization": f"Bearer {plaintext}"})
    assert r.status_code == 429
    body = r.json()
    assert body["code"] == "daily_limit"
    assert body["error"].startswith("You've reached your daily spending limit of $20.00.")
    assert CONTACT not in r.text


async def test_builder_turn_shows_contact(app, monkeypatch):
    from zerolag.builder.loop import run_turn
    from zerolag.builder.models import Project

    monkeypatch.setattr(
        app.state, "settings", app.state.settings.model_copy(update={"admin_emails": CONTACT})
    )
    async with app.state.sessionmaker() as s:
        user = User(email="bt@example.com", password_hash="x", daily_cap_usd=Decimal(1))
        s.add(user)
        await s.flush()
        _, token = await tokens.issue_token(s, user.id, "dev", "laptop")
        p = Project(owner_id=user.id, title="FAQ", prompt="An FAQ bot", status="conversing")
        s.add(p)
        await _spend(s, user, token, "1", datetime.now(UTC))
        p = await run_turn(app, s, p, "An FAQ bot")
    last = p.messages[-1]["text"]
    assert last.startswith("You've reached your daily spending limit of $1.00. It renews at ")
    assert last.endswith(" To raise it, contact boss@x.io.")


async def test_usage_today_reports_month(app, client, monkeypatch):
    monkeypatch.setattr(
        app.state, "settings", app.state.settings.model_copy(update={"admin_emails": CONTACT})
    )
    r = await client.post(
        "/api/auth/signup", json={"email": CONTACT, "password": "correct horse battery"}
    )
    assert r.status_code in (200, 201), r.text
    body = (await client.get("/api/usage/today")).json()
    assert {"monthly_cap_usd", "month_spent_usd", "limit_message"} <= body.keys()
    assert body["monthly_cap_usd"] is None
    assert body["limit_message"] is None
    async with app.state.sessionmaker() as s:
        from sqlalchemy import select

        user = await s.scalar(select(User).where(User.email == CONTACT))
        user.monthly_cap_usd = Decimal(3)
        _, token = await tokens.issue_token(s, user.id, "dev", "t")
        await _spend(s, user, token, "3", datetime.now(UTC))
    body = (await client.get("/api/usage/today")).json()
    assert body["monthly_cap_usd"] == "3.00"
    assert body["month_spent_usd"] == "3.000000"
    assert body["limit_message"].startswith("You've reached your monthly spending limit of $3.00.")
    assert body["limit_message"].endswith(" To raise it, contact boss@x.io.")


async def test_agent_spent_today_leaves_collaborators_tests_out(app):
    """A collaborator's test of an AI employee counts toward the helper allowance, never the
    owner's agents' share."""
    now = datetime(2026, 11, 27, 12, 0, tzinfo=UTC)
    async with app.state.sessionmaker() as s:
        user, employee = await _setup(s, email="share@example.com", purpose="employee")
        helper = User(email="share-helper@example.com", password_hash="x")
        s.add(helper)
        await s.flush()
        _, theirs = await tokens.issue_token(
            s, user.id, "employee", "t2", agent_id="agt_1", actor_user_id=helper.id
        )
        s.add_all(
            [
                _event(user.id, employee.id, now, "1", agent_id="agt_1"),
                _event(user.id, theirs.id, now, "2", agent_id="agt_1"),
            ]
        )
        await s.commit()
        assert await agent_spent_today(s, user.id, now) == Decimal("1.000000")
        assert await spent_today(s, user.id, now) == Decimal("3.000000")


# --- the user's own day: limits renew at midnight in their time zone ---------------------------

# 18:37 UTC on 16 Dec is 00:07 on 17 Dec in India (UTC+5:30).
IST_NOW = datetime(2026, 12, 16, 18, 37, tzinfo=UTC)


async def _ist_user(s, purpose="agent"):
    user, token = await _setup(s, purpose=purpose)
    user.timezone = "Asia/Kolkata"
    await s.commit()
    return user, token


async def test_daily_limit_renews_at_local_midnight(app):
    async with app.state.sessionmaker() as s:
        user, token = await _ist_user(s)
        # 16 Dec IST (18:30 UTC on 15 Dec .. 18:30 UTC on 16 Dec)
        await _spend(s, user, token, "20", datetime(2026, 12, 16, 10, tzinfo=UTC))
        assert await limit_refusal(s, user, _limits(), IST_NOW) is None
        assert await spent_today(s, user.id, IST_NOW, tz=user.timezone) == Decimal(0)
        await _spend(s, user, token, "20", datetime(2026, 12, 16, 18, 31, tzinfo=UTC))
        r = await limit_refusal(s, user, _limits(), IST_NOW)
    assert r is not None and r.code == "daily_limit"
    assert r.resets_at == datetime(2026, 12, 17, 18, 30, tzinfo=UTC)
    assert r.sentence == (
        "You've reached your daily spending limit of $20.00. "
        "It renews at 00:00 IST on 18 Dec (in 23 h 53 m)."
    )


async def test_without_a_time_zone_the_day_is_utc(app):
    async with app.state.sessionmaker() as s:
        user, token = await _setup(s)
        await _spend(s, user, token, "20", datetime(2026, 12, 16, 10, tzinfo=UTC))
        r = await limit_refusal(s, user, _limits(), IST_NOW)
    assert r is not None and r.resets_at == datetime(2026, 12, 17, tzinfo=UTC)
    assert "00:00 UTC on 17 Dec" in r.sentence


async def test_unknown_time_zone_falls_back_to_utc(app):
    async with app.state.sessionmaker() as s:
        user, token = await _setup(s)
        await _spend(s, user, token, "3", datetime(2026, 12, 16, 10, tzinfo=UTC))
        assert await spent_today(s, user.id, IST_NOW, tz="Not/AZone") == Decimal("3.000000")


async def test_agent_share_uses_the_local_day(app):
    async with app.state.sessionmaker() as s:
        user, token = await _ist_user(s)
        # yesterday in India, today in UTC
        await _spend(s, user, token, "12", datetime(2026, 12, 16, 12, tzinfo=UTC))
        assert await agent_spent_today(s, user.id, IST_NOW, tz=user.timezone) == Decimal(0)
        assert await spend_refusal(s, token, user, _limits(), IST_NOW) is None


async def test_month_starts_at_local_midnight_on_the_first(app):
    async with app.state.sessionmaker() as s:
        user, token = await _ist_user(s)
        # 00:30 IST on 1 Dec is 19:00 UTC on 30 Nov
        await _spend(s, user, token, "4", datetime(2026, 11, 30, 19, tzinfo=UTC))
        await _spend(s, user, token, "9", datetime(2026, 11, 30, 18, tzinfo=UTC))  # 30 Nov IST
        assert await spent_this_month(s, user.id, IST_NOW, tz=user.timezone) == Decimal("4.000000")


async def test_daylight_saving_day_is_from_midnight_to_midnight(app):
    async with app.state.sessionmaker() as s:
        user, token = await _setup(s)
        user.timezone = "America/New_York"
        user.daily_cap_usd = Decimal(1)
        await s.commit()
        # 8 Mar 2026 in New York is 23 hours long: 05:00 UTC .. 04:00 UTC next day
        now = datetime(2026, 3, 8, 12, tzinfo=UTC)
        await _spend(s, user, token, "1", datetime(2026, 3, 9, 3, 59, tzinfo=UTC))
        r = await limit_refusal(s, user, _limits(), now)
    assert r is not None and r.resets_at == datetime(2026, 3, 9, 4, tzinfo=UTC)
    assert "00:00 EDT on 9 Mar" in r.sentence
