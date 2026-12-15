"""The helper allowance: what collaborators may cause on one shared agent per day."""

import re
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select
from test_builder_loop import BUILDER_MODEL, QUESTION, Script, _msg, tool
from test_case_runs import (
    Judge,
    _key,  # noqa: F401  (autouse fixture: saved cases need a key)
)
from test_case_runs import _setup as _runs_setup
from test_employee_replay import PLAN, Scripted, _case
from test_employee_replay import text as reply_text
from test_employees import _owner
from test_generate_build import _login, _project
from test_sharing_routes import _join

from zerolag.accounts.models import User
from zerolag.employees import cases as ecases
from zerolag.employees import replay
from zerolag.generate.runner import CapReached, issue_preview_token
from zerolag.proxy.limits import (
    for_collaborator,
    helper_allowance,
    helper_spent_today,
    is_limit_refusal,
    spend_refusal,
    with_contact,
)
from zerolag.proxy.metering import UsageEvent
from zerolag.proxy.tokens import ModelToken, issue_token
from zerolag.runtime.models import AgentRuntime
from zerolag.sharing.models import ProjectShareSettings
from zerolag.tools.models import ToolEvent
from zerolag.versions import runs

SENTENCE = re.compile(
    r"^This agent's helper allowance for today is used up\. It renews at 00:00 UTC on "
    r"\d{1,2} [A-Z][a-z]{2} \(in [^)]+\)\.$"
)
TOO_MUCH = "The helper allowance must be between $0 and $1,000."


async def _shared(app):
    owner, oid = await _login(app)
    pid = await _project(app, oid, status="conversing")
    helper, hid = await _join(app, owner, pid)
    return owner, oid, helper, hid, pid


async def _usage(app, oid, cost: str, *, agent_id=None, actor=None, when=None, tool_cost=None):
    """One model call (and optionally one tool call) on a token of its own."""
    async with app.state.sessionmaker() as s:
        _, tok = await issue_token(
            s, oid, "preview", "spend", agent_id=agent_id, actor_user_id=actor
        )
        at = when or datetime.now(UTC)
        s.add(
            UsageEvent(
                owner_id=oid,
                agent_id=agent_id,
                token_id=tok.id,
                model_id=BUILDER_MODEL,
                cost_usd=Decimal(cost),
                status_code=200,
                latency_ms=1,
                streamed=False,
                created_at=at,
            )
        )
        if tool_cost is not None:
            s.add(
                ToolEvent(
                    owner_id=oid,
                    agent_id=agent_id,
                    token_id=tok.id,
                    tool="web_search",
                    status="ok",
                    cost_usd=Decimal(tool_cost),
                    latency_ms=1,
                    created_at=at,
                )
            )
        await s.commit()


async def _builder_tokens(app, oid) -> list[ModelToken]:
    async with app.state.sessionmaker() as s:
        rows = await s.scalars(
            select(ModelToken)
            .join(UsageEvent, UsageEvent.token_id == ModelToken.id)
            .where(ModelToken.owner_id == oid, ModelToken.purpose == "builder")
            .order_by(UsageEvent.created_at)
        )
        return list(rows.unique().all())


# --- whose turn it was ------------------------------------------------------------------------


async def test_collaborator_turn_spend_carries_actor_and_agent(app, upstream_mock):
    Script(
        upstream_mock,
        _msg([tool("ask_question", QUESTION)]),
        _msg([tool("ask_question", QUESTION)]),
    )
    owner, oid, helper, hid, pid = await _shared(app)
    assert (await owner.post(f"/api/projects/{pid}/messages", json={"text": "A bot"})).is_success
    assert (await helper.post(f"/api/projects/{pid}/messages", json={"text": "Hi"})).is_success
    mine, theirs = await _builder_tokens(app, oid)
    assert (mine.agent_id, mine.actor_user_id) == (None, None)
    assert (theirs.agent_id, theirs.actor_user_id) == (pid, hid)
    async with app.state.sessionmaker() as s:
        used = (await s.scalars(select(UsageEvent).where(UsageEvent.token_id == theirs.id))).all()
    assert [u.agent_id for u in used] == [pid]


# --- the refusal ------------------------------------------------------------------------------


async def test_used_up_allowance_refuses_the_collaborator_not_the_owner(app, upstream_mock):
    Script(upstream_mock, _msg([tool("ask_question", QUESTION)]))
    owner, _oid, helper, _hid, pid = await _shared(app)
    r = await owner.put(f"/api/projects/{pid}/sharing/allowance", json={"helperAllowanceUsd": "0"})
    assert r.status_code == 200, r.text
    r = await helper.post(f"/api/projects/{pid}/messages", json={"text": "Hi"})
    assert r.status_code == 200, r.text
    said = r.json()["messages"][-1]["text"]
    assert SENTENCE.match(said), said
    r = await owner.post(f"/api/projects/{pid}/messages", json={"text": "A bot"})
    assert r.json()["messages"][-1]["question"]["text"] == QUESTION["question"]


async def test_spend_under_the_allowance_passes(app):
    _owner_c, oid, _helper, hid, pid = await _shared(app)
    async with app.state.sessionmaker() as s:
        s.add(ProjectShareSettings(project_id=pid, helper_allowance_usd=Decimal("1.00")))
        await s.commit()
    await _usage(app, oid, "0.50", agent_id=pid, actor=hid)
    now = datetime.now(UTC)
    async with app.state.sessionmaker() as s:
        user = await s.get(User, oid)
        _, helper_tok = await issue_token(s, oid, "builder", "b", agent_id=pid, actor_user_id=hid)
        _, owner_tok = await issue_token(s, oid, "builder", "b2")
        settings = app.state.settings
        assert await spend_refusal(s, helper_tok, user, settings, now) is None
    await _usage(app, oid, "0.50", agent_id=pid, actor=hid)
    async with app.state.sessionmaker() as s:
        user = await s.get(User, oid)
        refusal = await spend_refusal(s, helper_tok, user, settings, now)
        assert refusal is not None and refusal.code == "helper_limit"
        assert SENTENCE.match(refusal.sentence), refusal.sentence
        assert refusal.resets_at == now.replace(
            hour=0, minute=0, second=0, microsecond=0
        ) + timedelta(days=1)
        assert await spend_refusal(s, owner_tok, user, settings, now) is None


def test_helper_sentence_is_a_limit_but_stays_the_helpers(settings):
    sentence = (
        "This agent's helper allowance for today is used up. It renews at 00:00 UTC on "
        "16 Dec (in 3 h 12 m)."
    )
    assert is_limit_refusal(sentence)
    assert for_collaborator(sentence) == sentence
    assert for_collaborator(f"The model call failed (429): {sentence}") == (
        f"The model call failed (429): {sentence}"
    )
    assert with_contact(sentence, "helper_limit", settings) == sentence


# --- the setting ------------------------------------------------------------------------------


async def test_owner_sets_and_clears_the_allowance(app, settings):
    owner, _oid, helper, _hid, pid = await _shared(app)
    body = (await owner.get(f"/api/projects/{pid}/sharing")).json()
    assert body["helperAllowanceUsd"] == "5.00" and body["helperAllowanceIsDefault"] is True
    assert body["helpersSpentTodayUsd"] == "0.00"
    r = await owner.put(
        f"/api/projects/{pid}/sharing/allowance", json={"helperAllowanceUsd": "7.50"}
    )
    assert r.status_code == 200, r.text
    assert r.json()["helperAllowanceUsd"] == "7.50"
    assert r.json()["helperAllowanceIsDefault"] is False
    assert set(r.json()) >= {"collaborators", "links", "helpersSpentTodayUsd"}
    async with app.state.sessionmaker() as s:
        assert await helper_allowance(s, pid, settings) == Decimal("7.50")
    r = await owner.put(f"/api/projects/{pid}/sharing/allowance", json={"helperAllowanceUsd": None})
    assert (r.json()["helperAllowanceUsd"], r.json()["helperAllowanceIsDefault"]) == ("5.00", True)
    async with app.state.sessionmaker() as s:
        assert await helper_allowance(s, pid, settings) == Decimal("5.00")
    r = await helper.put(
        f"/api/projects/{pid}/sharing/allowance", json={"helperAllowanceUsd": "100"}
    )
    assert (r.status_code, r.json()["detail"]) == (403, "Only the agent's owner can do that.")


@pytest.mark.parametrize("value", ["-1", "1000.01", "1.234", "abc", "NaN", "Infinity", True])
async def test_allowance_out_of_range_is_refused(app, value):
    owner, _oid, _helper, _hid, pid = await _shared(app)
    r = await owner.put(
        f"/api/projects/{pid}/sharing/allowance", json={"helperAllowanceUsd": value}
    )
    assert (r.status_code, r.json()["detail"]) == (400, TOO_MUCH)


@pytest.mark.parametrize(("value", "shown"), [("0", "0.00"), ("1000", "1000.00"), (2.5, "2.50")])
async def test_allowance_edges_are_kept(app, value, shown):
    owner, _oid, _helper, _hid, pid = await _shared(app)
    r = await owner.put(
        f"/api/projects/{pid}/sharing/allowance", json={"helperAllowanceUsd": value}
    )
    assert r.status_code == 200, r.text
    assert r.json()["helperAllowanceUsd"] == shown


async def test_helpers_spend_today_counts_only_helpers_on_this_agent(app, settings):
    owner, oid, _helper, hid, pid = await _shared(app)
    other = await _project(app, oid, status="conversing")
    await _usage(app, oid, "0.30", agent_id=pid, actor=hid, tool_cost="0.12")
    await _usage(app, oid, "1.00", agent_id=other, actor=hid)  # another agent
    await _usage(app, oid, "2.00", agent_id=pid)  # the owner's own
    yesterday = datetime.now(UTC) - timedelta(days=1, minutes=1)
    await _usage(app, oid, "3.00", agent_id=pid, actor=hid, when=yesterday)
    body = (await owner.get(f"/api/projects/{pid}/sharing")).json()
    assert body["helpersSpentTodayUsd"] == "0.42"
    async with app.state.sessionmaker() as s:
        assert await helper_spent_today(s, pid, datetime.now(UTC)) == Decimal("0.42")


async def test_case_run_spend_under_the_runtime_id_counts(app):
    owner, oid, _helper, hid, pid = await _shared(app)
    async with app.state.sessionmaker() as s:
        rt = AgentRuntime(project_id=pid, owner_id=oid)
        s.add(rt)
        await s.commit()
        rt_id = rt.id
    await _usage(app, oid, "0.25", agent_id=rt_id, actor=hid)
    body = (await owner.get(f"/api/projects/{pid}/sharing")).json()
    assert body["helpersSpentTodayUsd"] == "0.25"


# --- saved test runs --------------------------------------------------------------------------


async def test_collaborator_started_run_passes_the_actor(app, upstream_mock, monkeypatch):
    from zerolag.versions import runs as runs_mod

    seen: list[dict] = []

    async def fake(*a, **k):
        seen.append(k)
        return []

    monkeypatch.setattr(runs_mod, "run_cases", fake)
    c, pid = await _runs_setup(app, upstream_mock, Judge())
    helper, hid = await _join(app, c, pid)
    for who in (c, helper):
        r = await who.post(f"/api/projects/{pid}/cases/runs", json={"version": 1})
        assert r.status_code == 202, r.text
        await runs.wait_idle()
    assert [k.get("actor_user_id") for k in seen] == [None, hid]


async def test_preview_and_replay_tokens_carry_the_actor(app, monkeypatch):
    owner = await _owner(app)
    async with app.state.sessionmaker() as s:
        helper = User(email="helper@example.com", password_hash="x")
        s.add(helper)
        await s.commit()
        hid = helper.id
    _, token_id = await issue_preview_token(app, owner, None, [], actor_user_id=hid)
    monkeypatch.setattr(replay, "model_caller", lambda app_, p: Scripted([[reply_text("x")]]))
    cases = [ecases.validate_employee_case(_case())]
    await replay.replay_cases(
        app, owner, "proj", PLAN, "", cases, timedelta(minutes=5), actor_user_id=hid
    )
    async with app.state.sessionmaker() as s:
        preview = await s.get(ModelToken, token_id)
        replayed = await s.scalar(
            select(ModelToken).where(ModelToken.owner_id == owner, ModelToken.agent_id == "proj")
        )
    assert preview.actor_user_id == hid and replayed.actor_user_id == hid


async def test_replay_stops_on_the_helper_allowance(app, monkeypatch):
    owner = await _owner(app)
    sentence = (
        "This agent's helper allowance for today is used up. It renews at 00:00 UTC on "
        "16 Dec (in 3 h 12 m)."
    )

    async def refused(*a, **kw):
        from zerolag.assistant import runtime as jobs

        raise jobs.ModelError(sentence)

    monkeypatch.setattr(replay, "model_caller", lambda app_, p: refused)
    cases = [ecases.validate_employee_case(_case())]
    with pytest.raises(CapReached) as e:
        await replay.replay_cases(app, owner, "proj", PLAN, "", cases, timedelta(minutes=5))
    assert str(e.value) == sentence
