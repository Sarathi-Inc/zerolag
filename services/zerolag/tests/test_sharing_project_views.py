"""Who wrote each builder message, what the signed-in person may do on an agent, the agents
shared with them, and a collaborator's actions recorded as theirs (never auto-released)."""

import asyncio
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import select
from test_builder_loop import BUILDER_MODEL, QUESTION, Script, _msg, tool
from test_case_runs import Judge
from test_feedback_items import (
    FIX,
    _rate,
    _run,
    agent_runs,  # noqa: F401  (fixture)
)
from test_generate_build import _login, _project
from test_improve_api import FIXED, REGRESSED, _url
from test_improve_run import FakeRuns, _items, _setup
from test_prd import prd_data
from test_sharing_routes import _join
from test_sharing_routes_open import EDITED_CASE, KNOWS_HR, NEW_CASE, _learning, _tool, _tooled

from zerolag.accounts.models import User
from zerolag.autonomy import decide
from zerolag.autonomy import store as autonomy_store
from zerolag.builder import loop as builder_loop
from zerolag.feedback import sorter
from zerolag.feedback.models import FeedbackItem
from zerolag.improve import run as improve_run
from zerolag.improve import start as improve_start
from zerolag.improve.models import Improvement
from zerolag.proxy.metering import UsageEvent
from zerolag.proxy.tokens import issue_token
from zerolag.versions.models import AgentChange, SavedCase


@pytest.fixture(autouse=True)
def _sealing_key(app):
    """Saved cases and feedback are sealed, so these tests' app has a key."""
    app.state.settings = app.state.settings.model_copy(
        update={"zerolag_secret_key": SecretStr(Fernet.generate_key().decode())}
    )


async def _email(app, user_id: str) -> str:
    async with app.state.sessionmaker() as s:
        return (await s.get(User, user_id)).email


async def _shared(app):
    owner, oid = await _login(app)
    pid = await _project(app, oid, status="conversing")
    helper, hid = await _join(app, owner, pid)
    return owner, oid, helper, hid, pid


# --- who wrote it -----------------------------------------------------------------------------


async def test_collaborator_message_records_author(app, upstream_mock):
    Script(
        upstream_mock,
        _msg([tool("ask_question", QUESTION)]),
        _msg([tool("ask_question", QUESTION)]),
    )
    owner, _oid, helper, hid, pid = await _shared(app)
    r = await owner.post(f"/api/projects/{pid}/messages", json={"text": "An FAQ bot"})
    assert r.status_code == 200, r.text
    mine = [m for m in r.json()["messages"] if m["role"] == "user"][-1]
    assert "author" not in mine
    r = await helper.post(f"/api/projects/{pid}/messages", json={"text": "Customers"})
    assert r.status_code == 200, r.text
    theirs = [m for m in r.json()["messages"] if m["role"] == "user"][-1]
    assert theirs["text"] == "Customers"
    assert theirs["author"] == await _email(app, hid)


# --- what I can do ----------------------------------------------------------------------------


async def test_project_reports_role(app):
    owner, oid, helper, _hid, pid = await _shared(app)
    owner_email = await _email(app, oid)
    mine = (await owner.get(f"/api/projects/{pid}")).json()
    assert mine["access"] == {"role": "owner", "ownerEmail": owner_email}
    seen = (await helper.get(f"/api/projects/{pid}")).json()
    assert seen["access"] == {"role": "collaborator", "ownerEmail": owner_email}


# --- shared with me ---------------------------------------------------------------------------


async def test_shared_list(app):
    owner, oid, helper, _hid, pid = await _shared(app)
    own = (await owner.get("/api/projects")).json()
    r = await helper.get("/api/projects/shared")
    assert r.status_code == 200, r.text
    (row,) = r.json()
    assert row["id"] == pid and row["ownerEmail"] == await _email(app, oid)
    (owner_row,) = [p for p in own if p["id"] == pid]
    assert {k: v for k, v in row.items() if k != "ownerEmail"} == owner_row
    assert pid not in [p["id"] for p in (await helper.get("/api/projects")).json()]
    assert (await owner.get("/api/projects/shared")).json() == []


async def test_shared_list_leaves_out_a_disabled_owners_agents(app):
    _owner, oid, helper, _hid, _pid = await _shared(app)
    async with app.state.sessionmaker() as s:
        (await s.get(User, oid)).disabled_at = datetime.now(UTC)
        await s.commit()
    assert (await helper.get("/api/projects/shared")).json() == []


async def test_shared_list_needs_login(app):
    from httpx import ASGITransport, AsyncClient

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as anon:
        assert (await anon.get("/api/projects/shared")).status_code == 401


async def test_second_turn_while_busy_is_409(app, upstream_mock):
    Script(upstream_mock)
    _owner, _oid, helper, _hid, pid = await _shared(app)
    lock = builder_loop._locks.setdefault(pid, asyncio.Lock())
    await lock.acquire()  # the owner's turn is running
    try:
        r = await helper.post(f"/api/projects/{pid}/messages", json={"text": "hello"})
    finally:
        lock.release()
        builder_loop._locks.pop(pid, None)
    assert (r.status_code, r.json()) == (
        409,
        {"detail": "The builder is still working on your last message."},
    )


# --- the builder keeps browser tools and the owner's limit from a collaborator --------------


async def test_collaborator_cannot_add_browser_tools(kdb):
    await _tooled(kdb, KNOWS_HR)
    plan = prd_data(tools=["browser_task", "browser_status"])
    out = await _tool(kdb, "submit_prd", plan, collaborator=True)
    assert out.is_error and out.result == "Only the agent's owner can add knowledge or apps."


async def _spent(app, oid: str) -> None:
    async with app.state.sessionmaker() as s:
        (await s.get(User, oid)).daily_cap_usd = Decimal("1.00")
        _, dev = await issue_token(s, oid, "dev", "laptop")
        s.add(
            UsageEvent(
                owner_id=oid,
                token_id=dev.id,
                model_id=BUILDER_MODEL,
                cost_usd=Decimal("1.00"),
                status_code=200,
                latency_ms=1,
                streamed=False,
                created_at=datetime.now(UTC),
            )
        )
        await s.commit()


async def test_collaborator_sees_a_plain_limit_message(app, upstream_mock):
    Script(upstream_mock)
    owner, oid, helper, _hid, pid = await _shared(app)
    await _spent(app, oid)
    r = await helper.post(f"/api/projects/{pid}/messages", json={"text": "hello"})
    assert r.status_code == 200, r.text
    assert r.json()["messages"][-1]["text"] == (
        "This agent's owner has reached their spending limit for today. Try again later."
    )
    r = await owner.post(f"/api/projects/{pid}/messages", json={"text": "hello"})
    assert r.json()["messages"][-1]["text"].startswith(
        "You've reached your daily spending limit of $1.00."
    )


# --- a collaborator's actions are theirs ------------------------------------------------------


async def test_collaborator_rating_is_recorded_as_theirs(app, agent_runs):  # noqa: F811
    owner, oid = await _login(app)
    pid = await _project(app, oid, status="ready")
    helper, _hid = await _join(app, owner, pid)
    agent_runs["run_1"] = _run(
        "run_1", "2026-12-01T10:00:00+00:00", "Where is my order?", "Shipped."
    )
    app.state.assistant_model_caller = Judge(FIX)
    r = await _rate(owner, pid, rating="up")
    assert r.status_code == 201 and r.json()["source"] == "owner"
    r = await _rate(helper, pid, correction="Ask for the order number first.")
    assert r.status_code == 201, r.text
    assert r.json()["source"] == "collaborator"
    await sorter.wait_idle()
    async with app.state.sessionmaker() as s:
        items = list(await s.scalars(select(FeedbackItem).where(FeedbackItem.project_id == pid)))
        assert sorted(i.source for i in items) == ["collaborator", "owner"]
        (theirs,) = [i for i in items if i.source == "collaborator"]
        assert theirs.case_id is not None  # sorted like the owner's own rating
        changes = list(await s.scalars(select(AgentChange).where(AgentChange.project_id == pid)))
    assert [c.actor for c in changes if c.kind == "case_added"] == ["collaborator"]
    # a second rating of the same run by the collaborator replaces theirs, not the owner's
    r = await _rate(helper, pid, rating="up")
    assert r.status_code == 201 and r.json()["id"] == theirs.id


async def test_collaborator_case_changes_are_recorded_as_theirs(app, kdb):
    seed = await _learning(app)
    helper, owner, pid = seed["helper"], seed["owner"], seed["pid"]
    r = await helper.post(f"/api/projects/{pid}/cases", json={"case": NEW_CASE})
    assert r.status_code == 201 and r.json()["source"] == "collaborator", r.text
    cid = r.json()["id"]
    r = await helper.put(f"/api/projects/{pid}/cases/{seed['case']}", json={"case": EDITED_CASE})
    assert r.status_code == 200 and r.json()["source"] == "collaborator", r.text
    assert (await helper.delete(f"/api/projects/{pid}/cases/{cid}")).status_code == 204
    # the owner's own edit makes a collaborator's case theirs
    edited = {**EDITED_CASE, "input": "Where is my box?"}
    r = await owner.put(f"/api/projects/{pid}/cases/{seed['case']}", json={"case": edited})
    assert r.status_code == 200 and r.json()["source"] == "owner", r.text
    async with app.state.sessionmaker() as s:
        changes = list(
            await s.scalars(
                select(AgentChange)
                .where(AgentChange.project_id == pid)
                .order_by(AgentChange.created_at)
            )
        )
    assert [(c.kind, c.actor) for c in changes] == [
        ("case_added", "collaborator"),
        ("case_edited", "collaborator"),
        ("case_removed", "collaborator"),
        ("case_edited", "owner"),
    ]
    listed = (await owner.get(f"/api/projects/{pid}/changes")).json()
    actors = [c.get("actor") for c in listed["changes"] if c["kind"].startswith("case_")]
    assert "collaborator" in actors


async def _helper_improvement(app, monkeypatch, tables=FIXED):
    fr = FakeRuns(*tables)
    owner, oid, pid, v2, _fb, _judge = await _setup(app, monkeypatch, fr)
    await _items(
        app, pid, oid, fr.ids,
        [("b1", "b", "case_added", "Say sorry."), ("c1", "c", "case_added", None)],
    )  # fmt: skip
    helper, _hid = await _join(app, owner, pid)
    r = await helper.post(_url(pid), json={})
    assert r.status_code == 202, r.text
    assert (r.json()["trigger"], r.json()["canApprove"]) == ("collaborator", False)
    await asyncio.wait_for(improve_run.wait_idle(), 30)
    return owner, helper, oid, pid, v2, r.json()["id"]


async def test_collaborator_improvement_is_theirs_and_waits_for_the_owner(app, monkeypatch):
    owner, helper, _oid, pid, _v2, iid = await _helper_improvement(app, monkeypatch)
    seen = (await helper.get(_url(pid, f"/{iid}"))).json()
    assert (seen["status"], seen["trigger"], seen["canApprove"]) == (
        "review",
        "collaborator",
        False,
    )
    latest = (await helper.get(_url(pid, "/latest"))).json()["improvement"]
    assert latest["canApprove"] is False
    mine = (await owner.get(_url(pid, f"/{iid}"))).json()
    assert mine["canApprove"] is True
    await owner.aclose()
    await helper.aclose()


async def test_collaborator_retry_is_theirs(app, monkeypatch):
    owner, helper, _oid, pid, _v2, iid = await _helper_improvement(app, monkeypatch, REGRESSED)
    r = await owner.post(_url(pid, f"/{iid}/retry"), json={})
    assert r.status_code == 202 and r.json()["trigger"] == "owner", r.text
    await asyncio.wait_for(improve_run.wait_idle(), 30)
    r = await helper.post(_url(pid, f"/{iid}/retry"), json={})
    assert r.status_code == 202, r.text
    assert (r.json()["trigger"], r.json()["canApprove"]) == ("collaborator", False)
    await asyncio.wait_for(improve_run.wait_idle(), 30)
    async with app.state.sessionmaker() as s:
        assert (await s.get(Improvement, iid)).trigger == "collaborator"
    await owner.aclose()
    await helper.aclose()


# --- never released without the owner ---------------------------------------------------------


@pytest.fixture
def _automatic_ready(monkeypatch):
    from zerolag.autonomy import loop

    monkeypatch.setattr(loop, "in_use", lambda app: True)
    monkeypatch.setattr(decide, "ready_to_release", lambda card: True)


async def _at_automatic(app, oid, pid) -> None:
    async with app.state.sessionmaker() as s:
        (await autonomy_store.ensure_row(s, pid, oid)).standing = "automatic"
        await s.commit()


async def _decided(app, monkeypatch, trigger="fixes", prepare=None):
    """A built agent at Automatic whose improvement (started by `trigger`) reaches review and
    is decided; `prepare(app, oid, pid, ids)` runs before it starts."""
    fr = FakeRuns(*FIXED)
    c, oid, pid, _v2, _fb, _judge = await _setup(app, monkeypatch, fr)
    await _at_automatic(app, oid, pid)
    ids = await _items(
        app, pid, oid, fr.ids,
        [("b1", "b", "case_added", "Say sorry."), ("c1", "c", "case_added", None)],
    )  # fmt: skip
    if prepare is not None:
        await prepare(app, oid, pid, ids, fr.ids)
    row = await improve_start.start(app, pid, trigger)
    await asyncio.wait_for(improve_run.wait_idle(), 30)
    await c.aclose()
    async with app.state.sessionmaker() as s:
        return await s.get(Improvement, row.id)


async def test_collaborator_started_improvement_never_auto_releases(
    app, monkeypatch, _automatic_ready
):
    row = await _decided(app, monkeypatch, trigger="collaborator")
    assert (row.status, row.released_by, row.ask_reason) == ("review", None, None)
    async with app.state.sessionmaker() as s:
        assert await decide.undecided(s, row.project_id) is None


async def _collaborator_feedback(app, oid, pid, ids, _cases):
    async with app.state.sessionmaker() as s:
        (await s.get(FeedbackItem, ids["c1"])).source = "collaborator"
        await s.commit()


async def _collaborator_case(app, oid, pid, ids, cases):
    async with app.state.sessionmaker() as s:
        (await s.get(SavedCase, cases["a"])).source = "collaborator"
        await s.commit()


async def _collaborator_removed_a_case(app, oid, pid, ids, cases):
    async with app.state.sessionmaker() as s:
        s.add(
            AgentChange(
                project_id=pid,
                owner_id=oid,
                kind="case_removed",
                summary="Removed a saved test case.",
                actor="collaborator",
            )
        )
        await s.commit()


@pytest.mark.parametrize(
    "prepare",
    [_collaborator_feedback, _collaborator_case, _collaborator_removed_a_case],
    ids=["feedback", "case", "removed-case"],
)
async def test_collaborator_input_always_asks(app, monkeypatch, _automatic_ready, prepare):
    row = await _decided(app, monkeypatch, prepare=prepare)
    assert (row.status, row.released_by, row.ask_reason) == (
        "review",
        None,
        "It learned from a collaborator's feedback or tests, not yours.",
    )


async def test_without_collaborator_input_it_releases(app, monkeypatch, _automatic_ready):
    row = await _decided(app, monkeypatch)
    assert (row.status, row.released_by) == ("approved", "agent")


def test_new_values_are_allowed():
    from zerolag.feedback.models import SOURCES
    from zerolag.improve.models import IMPROVEMENT_TRIGGERS
    from zerolag.versions.models import ACTORS, CASE_SOURCES

    for values in (SOURCES, IMPROVEMENT_TRIGGERS, ACTORS, CASE_SOURCES):
        assert "collaborator" in values


async def test_shared_is_not_read_as_a_project_id(app):
    """`/api/projects/shared` is declared before `/{project_id}`."""
    owner, _oid = await _login(app)
    r = await owner.get("/api/projects/shared")
    assert (r.status_code, r.json()) == (200, [])
