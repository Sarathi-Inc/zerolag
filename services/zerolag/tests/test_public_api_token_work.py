"""Build from your own AI tool, plan 2 final review: work a personal token starts is the
token's. Its spend counts toward the token's cap (every model token the work issues carries
the token), and what it does is recorded as "token", never as the owner's own: Level 8 asks
the owner about it and never trusts it as the owner's ratings."""

# ruff: noqa: F401, F811

import asyncio
from datetime import UTC, datetime

import httpx
import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import select
from test_builder_loop import prd_input
from test_case_runs import Judge
from test_generate_build import (
    CASES,
    GOOD_PROMPT,
    Upstream,
    _msg,
    _project,
    done,
    settle,
    tool,
    write,
)
from test_generate_build import _login as _build_login
from test_improve_api import FIXED, _idle, _reviewed
from test_level8_anchors import _add
from test_outside_routes import _auth
from test_personal_tokens import _make
from test_public_api_try import CONTAINS, OTHER, _versioned
from test_runtime_preview import agents
from test_sharing_project_views import _automatic_ready, _decided

from zerolag.autonomy import decide, loop
from zerolag.builder import turns
from zerolag.builder.models import BuilderTurn, Project
from zerolag.feedback import sorter
from zerolag.feedback import store as fb_store
from zerolag.feedback.models import FeedbackItem
from zerolag.improve.anchors import load_anchors
from zerolag.improve.models import Improvement
from zerolag.outside import tokens
from zerolag.outside.models import TokenRequest
from zerolag.proxy.tokens import ModelToken
from zerolag.versions import runs
from zerolag.versions.models import AgentChange, SavedCase


@pytest.fixture(autouse=True)
def _key(app):
    app.state.settings = app.state.settings.model_copy(
        update={"zerolag_secret_key": SecretStr(Fernet.generate_key().decode())}
    )


async def _model_tokens(app, owner_id: str, since: datetime | None = None) -> list[ModelToken]:
    async with app.state.sessionmaker() as s:
        stmt = select(ModelToken).where(ModelToken.owner_id == owner_id)
        if since is not None:
            stmt = stmt.where(ModelToken.created_at >= since)
        return list(await s.scalars(stmt))


def _build_replies() -> list[dict]:
    return [
        _msg([write("prompt.md", GOOD_PROMPT), write("tests/cases.yaml", CASES)]),
        _msg([done()]),
    ]


# --- spend: the token's cap -------------------------------------------------------------------


async def test_a_build_approved_by_a_token_spends_on_the_token(app, client, upstream_mock):
    Upstream(upstream_mock, *_build_replies())
    _c, oid = await _build_login(app)
    pid = await _project(app, oid)  # no risky action: approved at once
    token, plain = await _make(app, oid, permissions=["build"])
    r = await client.post(f"/v1/agents/{pid}/plan/approve", headers=_auth(plain))
    assert r.status_code == 200, r.text
    await settle()
    async with app.state.sessionmaker() as s:
        assert (await s.get(Project, pid)).status == "ready"
        made = await s.scalar(
            select(AgentChange).where(AgentChange.project_id == pid, AgentChange.kind == "version")
        )
    assert made.actor == "token"
    issued = await _model_tokens(app, oid)
    assert {t.purpose for t in issued} >= {"builder", "preview"}
    assert all(t.personal_token_id == token.id for t in issued)


async def test_the_studios_build_stays_the_owners(app, upstream_mock):
    Upstream(upstream_mock, *_build_replies())
    c, oid = await _build_login(app)
    pid = await _project(app, oid)
    r = await c.post(f"/api/projects/{pid}/approve", json={})
    assert r.status_code == 200, r.text
    await settle()
    async with app.state.sessionmaker() as s:
        made = await s.scalar(
            select(AgentChange).where(AgentChange.project_id == pid, AgentChange.kind == "version")
        )
    assert made.actor == "owner"
    issued = await _model_tokens(app, oid)
    assert issued and all(t.personal_token_id is None for t in issued)
    await c.aclose()


async def test_a_test_run_a_token_starts_spends_on_the_token(app, client, upstream_mock):
    oid, pid, h, _p = await _versioned(app, upstream_mock)
    r = await client.post(f"/v1/agents/{pid}/tests", json={"case": CONTAINS}, headers=h)
    assert r.status_code == 201, r.text
    async with app.state.sessionmaker() as s:
        assert (await s.get(SavedCase, r.json()["id"])).source == "token"
        token = await s.scalar(
            select(tokens.PersonalToken).where(tokens.PersonalToken.owner_id == oid)
        )
    since = datetime.now(UTC)
    r = await client.post(f"/v1/agents/{pid}/tests/runs", json={}, headers=h)
    assert r.status_code == 202, r.text
    await asyncio.wait_for(runs.wait_idle(), 60)
    issued = await _model_tokens(app, oid, since)
    assert issued and all(t.personal_token_id == token.id for t in issued)


async def test_an_improvement_a_token_starts_spends_on_the_token(app, client, monkeypatch):
    _c, oid, pid, _v2, iid, _ids, _fr = await _reviewed(app, monkeypatch)
    token, plain = await _make(app, oid, permissions=["build"])
    h = _auth(plain)
    r = await client.post(f"/v1/agents/{pid}/improvements/{iid}/discard", json={}, headers=h)
    assert r.status_code == 200, r.text
    since = datetime.now(UTC)
    r = await client.post(f"/v1/agents/{pid}/improvements", headers=h)
    assert r.status_code == 202, r.text
    await _idle()
    async with app.state.sessionmaker() as s:
        assert (await s.get(Improvement, r.json()["id"])).trigger == "token"
    issued = await _model_tokens(app, oid, since)
    assert any(t.purpose == "improver" for t in issued)
    assert all(t.personal_token_id == token.id for t in issued)


async def test_the_cap_check_reads_the_tokens_own_cap(app, client):
    """The real check: a token whose cap is spent can't start an agent."""
    from decimal import Decimal

    from zerolag.proxy.metering import UsageEvent
    from zerolag.proxy.tokens import issue_token

    _c, oid = await _build_login(app)
    token, plain = await _make(app, oid, permissions=["build"], daily_cap_usd=Decimal("1.00"))
    async with app.state.sessionmaker() as s:
        _p, mt = await issue_token(s, oid, "builder", "x", personal_token_id=token.id)
        s.add(
            UsageEvent(
                owner_id=oid,
                token_id=mt.id,
                model_id="anthropic/claude-sonnet-5-5",
                input_tokens=1,
                output_tokens=1,
                cost_usd=Decimal("2.00"),
                status_code=200,
                latency_ms=1,
                streamed=False,
            )
        )
        await s.commit()
    r = await client.post("/v1/agents", json={"message": "An FAQ bot"}, headers=_auth(plain))
    assert r.status_code == 429, r.text
    assert r.json()["detail"].startswith("This token has reached its daily spending cap")
    async with app.state.sessionmaker() as s:
        assert await s.scalar(select(Project).where(Project.owner_id == oid)) is None


# --- Level 8: a token's work is never the owner's own ----------------------------------------


async def _token_feedback(app, oid, pid, ids, _cases, _owner=None):
    async with app.state.sessionmaker() as s:
        (await s.get(FeedbackItem, ids["c1"])).source = "token"
        await s.commit()


async def _token_correction_sorted(app, oid, pid, ids, _cases, _owner=None):
    """A token's thumbs-down with a correction, sorted as a fix: its case is the token's."""
    sealed = fb_store.seal_content({"correction": "Say sorry."}, app.state.settings)
    async with app.state.sessionmaker() as s:
        item = FeedbackItem(
            project_id=pid, owner_id=oid, source="token", origin="test", run_id="run_tok",
            rating="down", content_ciphertext=sealed,
        )  # fmt: skip
        s.add(item)
        await s.flush()
        project = await s.get(Project, pid)
        case = {"example": 0, "input": "Token case", "checks": [{"kind": "contains", "value": "x"}]}
        verdict = {"label": "fix", "reason": "r", "duplicateOf": None, "draft": case}
        await sorter._apply(s, app.state.settings, project, item, verdict)
        made = await s.get(SavedCase, item.case_id)
        assert made is not None and made.source == "token"
        change = await s.scalar(
            select(AgentChange)
            .where(AgentChange.kind == "case_added")
            .order_by(AgentChange.created_at.desc())
            .limit(1)
        )
        assert change.actor == "token"
        await s.commit()


@pytest.mark.parametrize(
    "prepare", [_token_feedback, _token_correction_sorted], ids=["feedback", "correction"]
)
async def test_a_tokens_input_always_asks_on_an_automatic_agent(
    app, monkeypatch, _automatic_ready, prepare
):
    row = await _decided(app, monkeypatch, prepare=prepare)
    assert (row.status, row.released_by, row.ask_reason) == ("review", None, decide.FROM_TOKENS)


async def test_the_owners_input_still_releases(app, monkeypatch, _automatic_ready):
    row = await _decided(app, monkeypatch)
    assert (row.status, row.released_by) == ("approved", "agent")


async def test_an_improvement_a_token_started_waits_for_the_owner(
    app, monkeypatch, _automatic_ready
):
    row = await _decided(app, monkeypatch, trigger="token")
    assert (row.status, row.released_by) == ("review", None)
    async with app.state.sessionmaker() as s:
        assert await decide.undecided(s, row.project_id) is None


async def test_a_tokens_ratings_are_never_anchors_or_owner_corrections(app):
    _c, oid = await _build_login(app)
    pid = await _project(app, oid)
    ok = {"input": "hi", "output": "hello"}
    fixed = {**ok, "correction": "Say sorry."}
    ids = await _add(
        app,
        pid,
        oid,
        [
            ("owner_up", "owner", "up", ok),
            ("token_up", "token", "up", ok),
            ("token_down", "token", "down", fixed),
            ("owner_down", "owner", "down", fixed),
        ],
    )
    draft = fb_store.seal_content({"input": "hi", "checks": []}, app.state.settings)
    async with app.state.sessionmaker() as s:
        for name in ("token_down", "owner_down"):
            item = await s.get(FeedbackItem, ids[name])
            item.status, item.draft_ciphertext = "case_waiting", draft
        await s.commit()
    async with app.state.sessionmaker() as s:
        anchors = await load_anchors(s, app.state.settings, pid)
        corrections = await loop._owner_corrections(s, app.state.settings, pid)
    assert {a.item_id for a in anchors} == {ids["owner_up"], ids["owner_down"]}
    assert [i.id for i in corrections] == [ids["owner_down"]]


# --- Can ask: only as far as the token reaches -------------------------------------------------


async def test_can_ask_keeps_members_out_of_the_tokens_reach(app, client):
    from test_public_api_change import _listed, _team

    _c, oid, lead, a, b = await _team(app, status="paused")  # a paused lead: no request
    async with app.state.sessionmaker() as s:
        from zerolag.handoffs import members

        await members.set_can_ask(s, oid, lead, [b])  # b: out of the token's reach
        await s.commit()
    _t, plain = await _make(
        app, oid, permissions=["build"], all_agents=False, project_ids=[lead, a]
    )
    r = await client.put(
        f"/v1/agents/{lead}/can-ask", json={"member_ids": [a]}, headers=_auth(plain)
    )
    assert r.status_code == 200, r.text
    assert [m["id"] for m in r.json()["members"]] == [a]  # b isn't named to the token
    assert sorted(await _listed(app, oid, lead)) == sorted([a, b])
    # emptying the list empties only what it reaches
    r = await client.put(
        f"/v1/agents/{lead}/can-ask", json={"member_ids": []}, headers=_auth(plain)
    )
    assert r.status_code == 200 and r.json()["members"] == []
    assert await _listed(app, oid, lead) == [b]


async def test_a_can_ask_request_keeps_members_out_of_reach(app, client):
    from test_public_api_change import DECIDE, _listed, _team

    c, oid, lead, a, b = await _team(app)  # active: a request
    async with app.state.sessionmaker() as s:
        from zerolag.handoffs import members

        await members.set_can_ask(s, oid, lead, [b])
        await s.commit()
    _t, plain = await _make(
        app, oid, permissions=["build"], all_agents=False, project_ids=[lead, a]
    )
    r = await client.put(
        f"/v1/agents/{lead}/can-ask", json={"member_ids": [a]}, headers=_auth(plain)
    )
    assert r.status_code == 202, r.text
    rid = r.json()["request"]["id"]
    r = await c.post(f"/api/token-requests/{rid}/decision", json={"approve": True})
    assert r.json()["status"] == "approved", r.json()
    assert [m["id"] for m in r.json()["result"]["members"]] == [a]
    assert sorted(await _listed(app, oid, lead)) == sorted([a, b])


# --- revoke races ------------------------------------------------------------------------------


async def test_a_request_or_turn_after_a_revoke_is_refused(app):
    _c, oid = await _build_login(app)
    pid = await _project(app, oid)
    token, _plain = await _make(app, oid, permissions=["build"])
    async with app.state.sessionmaker() as s:
        await tokens.revoke(s, app.state.settings, oid, token.id)
        await s.commit()
    from zerolag.public_api import requests

    async with app.state.sessionmaker() as s:
        project = await s.get(Project, pid)
        with pytest.raises(tokens.OutsideRefused) as refused:
            await requests.create(s, token, "approve_plan", project, "x", {}, {})
    assert (refused.value.status, refused.value.sentence) == (401, tokens.BAD_TOKEN)
    async with app.state.sessionmaker() as s:
        project = await s.get(Project, pid)
        with pytest.raises(tokens.OutsideRefused) as refused:
            await turns.start(app, s, project, "Hello", token, None)
    assert (refused.value.status, refused.value.sentence) == (401, tokens.BAD_TOKEN)
    async with app.state.sessionmaker() as s:
        assert await s.scalar(select(TokenRequest)) is None
        assert await s.scalar(select(BuilderTurn)) is None


async def test_a_revoke_waits_for_a_request_being_made_then_declines_it(app):
    """The token row lock: a revoke during a request's transaction declines it after."""
    _c, oid = await _build_login(app)
    pid = await _project(app, oid)
    token, _plain = await _make(app, oid, permissions=["build"])
    from zerolag.public_api import requests

    async with app.state.sessionmaker() as s:
        project = await s.get(Project, pid)
        made = await requests.create(s, token, "approve_plan", project, "x", {}, {})

        async def revoke() -> None:
            async with app.state.sessionmaker() as r:
                await tokens.revoke(r, app.state.settings, oid, token.id)
                await r.commit()

        revoking = asyncio.create_task(revoke())
        await asyncio.sleep(0.2)
        assert not revoking.done()  # it waits for the request's transaction
        await s.commit()
    await asyncio.wait_for(revoking, 10)
    async with app.state.sessionmaker() as s:
        assert (await s.get(TokenRequest, made.id)).status == "declined"


# --- one token, start to feedback --------------------------------------------------------------


async def _turn_done(app, turn_id: str) -> BuilderTurn:
    for _ in range(500):
        async with app.state.sessionmaker() as s:
            turn = await s.get(BuilderTurn, turn_id)
        if turn is not None and turn.status in ("done", "failed"):
            return turn
        await asyncio.sleep(0.01)
    raise AssertionError("the turn never ended")


async def test_a_token_from_start_to_feedback_spends_and_counts_as_the_token(
    app, client, upstream_mock, agents
):
    """start_agent -> approve_plan (a read-only chat agent: approved at once) -> run_tests ->
    give_feedback, with confirmations on: every model token carries the personal token, and
    nothing it made is the owner's own."""
    plan_reply = _msg([{"type": "text", "text": "Here is the plan."}], "end_turn")
    Upstream(upstream_mock, _msg([tool("submit_prd", prd_input())]), plan_reply, *_build_replies())
    app.state.assistant_model_caller = Judge()
    _c, oid = await _build_login(app)
    token, plain = await _make(app, oid, permissions=["build"], confirm_risky=True)
    h = _auth(plain)

    r = await client.post("/v1/agents", json={"message": "An FAQ bot for my cafe"}, headers=h)
    assert r.status_code == 202, r.text
    pid = r.json()["agent"]["id"]
    turn = await _turn_done(app, r.json()["turn"]["id"])
    assert turn.status == "done", turn.error

    r = await client.post(f"/v1/agents/{pid}/plan/approve", headers=h)
    assert r.status_code == 200, r.text  # approved at once: no request
    await settle()
    async with app.state.sessionmaker() as s:
        assert (await s.get(Project, pid)).status == "ready"

    r = await client.post(f"/v1/agents/{pid}/tests", json={"case": OTHER}, headers=h)
    assert r.status_code == 201, r.text  # the build saved its own cases already
    r = await client.post(f"/v1/agents/{pid}/tests/runs", json={}, headers=h)
    assert r.status_code == 202, r.text
    await asyncio.wait_for(runs.wait_idle(), 60)

    r = await client.post(f"/v1/agents/{pid}/preview", json={}, headers=h)
    assert r.status_code == 200, r.text
    r = await client.post(
        f"/v1/agents/{pid}/preview/runs", json={"input": "Can I sue you?"}, headers=h
    )
    assert r.status_code == 200, r.text
    run_id = r.json()["id"]
    body = {"run_id": run_id, "rating": "down", "correction": "Say you can't help with that."}
    r = await client.post(f"/v1/agents/{pid}/feedback", json=body, headers=h)
    assert r.status_code == 201, r.text
    await asyncio.wait_for(sorter.wait_idle(), 30)

    async with app.state.sessionmaker() as s:
        assert await s.scalar(select(TokenRequest)) is None
        sources = set(await s.scalars(select(FeedbackItem.source)))
        sources |= set(await s.scalars(select(SavedCase.source).where(SavedCase.project_id == pid)))
        actors = set(await s.scalars(select(AgentChange.actor)))
    assert "owner" not in sources and "token" in sources  # its test and its rating
    assert actors == {"token"}
    issued = await _model_tokens(app, oid)
    assert {t.purpose for t in issued} >= {"builder", "preview"}
    assert all(t.personal_token_id == token.id for t in issued), [
        (t.purpose, t.personal_token_id) for t in issued
    ]
