"""Build-from-your-AI-tool plan 1, Task 2: a personal token's own daily spending cap."""

# ruff: noqa: F401, F811

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select
from test_assistant_brain import Script
from test_limits import _event
from test_memory_jobs import FINAL
from test_outside_tasks import _until, gate, krunning, running_app, settings
from test_outside_token_tasks import _jobs_on, _token_employee

from zerolag.accounts.models import User
from zerolag.assistant.models import AssistantJob
from zerolag.outside import intake, tokens
from zerolag.outside.keys import OutsideRefused
from zerolag.proxy import tokens as model_tokens
from zerolag.proxy.limits import limit_code, spend_refusal, token_spent_today
from zerolag.proxy.tokens import ModelToken

TOKEN_SENTENCE = "This token has reached its daily spending cap of $10.00. It renews at "


async def _setup(app, *, token_cap="10.00", owner_cap=None):
    """An owner, a Delegate-only personal token with `token_cap`, and one model token of
    that personal token and one of the owner's own (a Studio job)."""
    async with app.state.sessionmaker() as db:
        user = User(email="ts@example.com", password_hash="x")
        db.add(user)
        await db.flush()
        pt, _ = await tokens.create(
            db,
            user.id,
            name="Claude Code",
            permissions=["delegate"],
            all_agents=True,
            project_ids=[],
            daily_cap_usd=Decimal(token_cap),
            confirm_risky=True,
            expires_at=datetime.now(UTC) + timedelta(days=30),
        )
        if owner_cap is not None:
            user.daily_cap_usd = Decimal(owner_cap)
        _, mine = await model_tokens.issue_token(
            db, user.id, "assistant_outside", "t", agent_id="agt_1", personal_token_id=pt.id
        )
        _, own = await model_tokens.issue_token(db, user.id, "assistant", "t", agent_id="agt_1")
        await db.commit()
        return user.id, pt.id, mine.id, own.id


async def _spend(app, owner_id, token_id, cost, when):
    async with app.state.sessionmaker() as db:
        db.add(_event(owner_id, token_id, when, cost))
        await db.commit()


async def _start_refusal(app, token_id):
    async with app.state.sessionmaker() as db:
        pt = await db.get(tokens.PersonalToken, token_id)
    with pytest.raises(OutsideRefused) as e:
        await intake.start(app, None, pt, {"input": "Do the thing."}, None)
    return e.value


async def test_task_jobs_carry_the_token(running_app):
    app = running_app
    employee, token = await _token_employee(app)
    Script(app, [FINAL])
    task = await intake.start(app, employee, token, {"input": "Sort the new leads."}, None)
    done = await _until(app, task.id, "succeeded")
    (job,) = await _jobs_on(app, done.thread_id)
    assert job.personal_token_id == token.id
    async with app.state.sessionmaker() as db:
        model_token = await db.get(ModelToken, job.token_id)
    assert model_token.personal_token_id == token.id


async def test_token_cap_refuses_new_tasks(app):
    now = datetime.now(UTC)
    owner, pt, mine, _own = await _setup(app)
    await _spend(app, owner, mine, "9.99", now)
    await _spend(app, owner, mine, "5", now - timedelta(days=1, hours=1))  # yesterday
    async with app.state.sessionmaker() as db:
        assert await token_spent_today(db, pt, now, None) == Decimal("9.99")
    await _spend(app, owner, mine, "0.01", now)
    refused = await _start_refusal(app, pt)
    assert refused.status == 429
    assert refused.sentence.startswith(TOKEN_SENTENCE)
    assert limit_code(refused.sentence) == "token_limit"


async def test_yesterdays_spend_does_not_count(app):
    now = datetime.now(UTC)
    owner, pt, mine, _own = await _setup(app)
    await _spend(app, owner, mine, "10", now - timedelta(days=1, hours=1))
    async with app.state.sessionmaker() as db:
        assert await token_spent_today(db, pt, now, None) == 0
        pt_row = await db.get(tokens.PersonalToken, pt)
    await intake.check_can_start(app, pt_row)  # no refusal


async def test_token_cap_stops_spend_at_the_gateway(app):
    now = datetime.now(UTC)
    owner, _pt, mine, own = await _setup(app)
    await _spend(app, owner, mine, "10", now)
    async with app.state.sessionmaker() as db:
        user = await db.get(User, owner)
        refusal = await spend_refusal(
            db, await db.get(ModelToken, mine), user, app.state.settings, now
        )
        assert refusal is not None and refusal.code == "token_limit"
        assert refusal.sentence.startswith(TOKEN_SENTENCE)
        # The owner's own tokens are not held to it.
        other = await spend_refusal(
            db, await db.get(ModelToken, own), user, app.state.settings, now
        )
    assert other is None


async def test_owner_cap_lower_wins(app):
    now = datetime.now(UTC)
    owner, pt, mine, _own = await _setup(app, owner_cap="3.00")
    await _spend(app, owner, mine, "3", now)
    refused = await _start_refusal(app, pt)
    assert refused.sentence.startswith("You've reached your daily spending limit of $3.00.")
    async with app.state.sessionmaker() as db:
        user = await db.get(User, owner)
        refusal = await spend_refusal(
            db, await db.get(ModelToken, mine), user, app.state.settings, now
        )
    assert refusal.code == "daily_limit"


async def test_other_work_is_not_counted(app):
    now = datetime.now(UTC)
    owner, pt, _mine, own = await _setup(app)
    await _spend(app, owner, own, "4", now)
    async with app.state.sessionmaker() as db:
        assert await token_spent_today(db, pt, now, None) == 0
        pt_row = await db.get(tokens.PersonalToken, pt)
    await intake.check_can_start(app, pt_row)
