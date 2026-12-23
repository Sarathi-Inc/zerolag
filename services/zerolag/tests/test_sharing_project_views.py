"""Who wrote each builder message, what the signed-in person may do on an agent, the agents
shared with them, and a collaborator's actions recorded as theirs (never auto-released)."""

import asyncio
import json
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
from test_improve_run import FakeRuns, _items, _old_stamp, _setup
from test_prd import prd_data
from test_runtime_activity import task_agent  # noqa: F401  (fixture)
from test_runtime_preview import agents  # noqa: F401  (fixture)
from test_sharing_routes import _join
from test_sharing_routes_open import EDITED_CASE, KNOWS_HR, NEW_CASE, _learning, _tool, _tooled

from zerolag.accounts.models import User
from zerolag.autonomy import decide
from zerolag.autonomy import store as autonomy_store
from zerolag.builder import loop as builder_loop
from zerolag.builder.models import PrdVersion, Project
from zerolag.feedback import sorter
from zerolag.feedback.models import FeedbackItem
from zerolag.generate.models import Build
from zerolag.improve import run as improve_run
from zerolag.improve import start as improve_start
from zerolag.improve.models import Improvement
from zerolag.proxy.limits import OWNER_LIMIT_MESSAGE
from zerolag.proxy.metering import UsageEvent
from zerolag.proxy.tokens import issue_token
from zerolag.versions.models import AgentChange, AgentVersion, CaseRun, SavedCase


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


async def test_collaborator_message_records_author(app, kdb, upstream_mock):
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


async def test_project_reports_role(app, kdb):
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
    assert row["isEmployee"] is False
    assert row["access"] == "collaborator"
    shown = {k: v for k, v in row.items() if k not in ("ownerEmail", "isEmployee", "access")}
    assert shown == owner_row
    assert pid not in [p["id"] for p in (await helper.get("/api/projects")).json()]
    assert (await owner.get("/api/projects/shared")).json() == []


async def test_shared_list_marks_an_ai_employee(app):
    from zerolag.employees.models import Employee

    _owner, oid, helper, _hid, pid = await _shared(app)
    async with app.state.sessionmaker() as s:
        s.add(Employee(project_id=pid, owner_id=oid, prd_version=1, status="active"))
        await s.commit()
    (row,) = (await helper.get("/api/projects/shared")).json()
    assert row["id"] == pid and row["isEmployee"] is True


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


async def test_collaborator_sees_a_plain_limit_message(app, kdb, upstream_mock):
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
    is decided; `prepare(app, oid, pid, ids, cases, owner)` runs before it
    starts."""
    fr = FakeRuns(*FIXED)
    c, oid, pid, _v2, _fb, _judge = await _setup(app, monkeypatch, fr)
    await _at_automatic(app, oid, pid)
    ids = await _items(
        app, pid, oid, fr.ids,
        [("b1", "b", "case_added", "Say sorry."), ("c1", "c", "case_added", None)],
    )  # fmt: skip
    if prepare is not None:
        await prepare(app, oid, pid, ids, fr.ids, c)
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


async def _collaborator_feedback(app, oid, pid, ids, _cases, _owner=None):
    async with app.state.sessionmaker() as s:
        (await s.get(FeedbackItem, ids["c1"])).source = "collaborator"
        await s.commit()


async def _collaborator_case(app, oid, pid, ids, cases, _owner=None):
    async with app.state.sessionmaker() as s:
        (await s.get(SavedCase, cases["a"])).source = "collaborator"
        await s.commit()


async def _collaborator_removed_a_case(app, oid, pid, ids, cases, _owner=None):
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
        decide.FROM_COLLABORATORS,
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


# --- versions a collaborator makes are theirs, and always ask -------------------------------


async def _base_made_by_collaborator(app, oid, pid, ids, cases, _owner=None):
    """A collaborator removed a case, then rebuilt: the current version is theirs."""
    await _collaborator_removed_a_case(app, oid, pid, ids, cases)
    async with app.state.sessionmaker() as s:
        current = await s.scalar(
            select(AgentVersion)
            .where(AgentVersion.project_id == pid)
            .order_by(AgentVersion.number.desc())
            .limit(1)
        )
        change = await s.scalar(
            select(AgentChange).where(
                AgentChange.project_id == pid,
                AgentChange.kind == "version",
                AgentChange.version_number == current.number,
            )
        )
        change.actor = "collaborator"
        change.created_at = datetime.now(UTC)  # made after the removal
        await s.commit()


async def _collaborator_accepted_feedback(app, oid, pid, ids, cases, owner):
    from zerolag.feedback import store as fb_store

    helper, _hid = await _join(app, owner, pid)
    async with app.state.sessionmaker() as s:
        item = FeedbackItem(
            project_id=pid,
            owner_id=oid,
            source="owner",
            origin="activity",
            run_id="run_accept",
            rating="down",
            content_ciphertext=fb_store.seal_content({"correction": None}, app.state.settings),
        )
        s.add(item)
        await s.commit()
        fid = item.id
    case = {"example": 0, "input": "Accepted one", "checks": [{"kind": "contains", "value": "x"}]}
    r = await helper.post(f"/api/projects/{pid}/feedback/{fid}/accept", json={"case": case})
    assert r.status_code == 200, r.text
    async with app.state.sessionmaker() as s:
        made = await s.get(SavedCase, (await s.get(FeedbackItem, fid)).case_id)
        assert made.source == "collaborator"
    await helper.aclose()


@pytest.mark.parametrize(
    "prepare",
    [_base_made_by_collaborator, _collaborator_accepted_feedback],
    ids=["removed-then-rebuilt", "accepted-feedback"],
)
async def test_collaborator_versions_and_accepts_always_ask(
    app, monkeypatch, _automatic_ready, prepare
):
    row = await _decided(app, monkeypatch, prepare=prepare)
    assert (row.status, row.released_by, row.ask_reason) == (
        "review",
        None,
        decide.FROM_COLLABORATORS,
    )


async def test_owner_version_after_a_collaborator_removal_releases(
    app, monkeypatch, _automatic_ready
):
    """Rule (c) is anchored at the last version not made by a collaborator."""

    async def removed_long_ago(app, oid, pid, ids, cases, _owner=None):
        async with app.state.sessionmaker() as s:
            s.add(
                AgentChange(
                    project_id=pid,
                    owner_id=oid,
                    kind="case_removed",
                    summary="Removed a saved test case.",
                    actor="collaborator",
                    created_at=datetime(2026, 1, 1, tzinfo=UTC),
                )
            )
            await s.commit()

    row = await _decided(app, monkeypatch, prepare=removed_long_ago)
    assert (row.status, row.released_by) == ("approved", "agent")


async def test_collaborator_builds_record_their_version(app, kdb, monkeypatch):
    from zerolag.builder import routes as builder_routes
    from zerolag.generate import build as build_mod
    from zerolag.generate import routes as generate_routes
    from zerolag.versions.store import add_version  # noqa: F401  (the path under test)

    seen: list[str] = []
    helpers: list[str | None] = []

    async def capture(
        app_, db, project, prd_version, slots=None, actor="owner", actor_user_id=None, **_kw
    ):
        seen.append(actor)
        helpers.append(actor_user_id)  # whose build counts toward the helper allowance
        raise build_mod.BuildConflict("captured")

    monkeypatch.setattr(builder_routes, "start_build", capture)
    monkeypatch.setattr(generate_routes, "start_build", capture)
    fr = FakeRuns(*FIXED)
    owner, _oid, pid, _v2, _fb, _judge = await _setup(app, monkeypatch, fr)
    helper, hid = await _join(app, owner, pid)
    async with app.state.sessionmaker() as s:
        for v in await s.scalars(select(PrdVersion).where(PrdVersion.project_id == pid)):
            v.approved_at = datetime.now(UTC)
        built = list(await s.scalars(select(Build.id).where(Build.project_id == pid)))
        await s.commit()
    for bid in built:  # so a template rebuild has something to do
        await _old_stamp(app, bid)
    for path in ("rebuild", "rebuild-template"):
        r = await helper.post(f"/api/projects/{pid}/{path}", json={})
        assert (r.status_code, r.json()["detail"]) == (409, "captured"), (path, r.text)
        r = await owner.post(f"/api/projects/{pid}/{path}", json={})
        assert r.status_code == 409, r.text
    assert seen == ["collaborator", "owner", "collaborator", "owner"]
    assert helpers == [hid, None, hid, None]
    await owner.aclose()
    await helper.aclose()


async def test_collaborator_approve_records_their_version(app, kdb, monkeypatch):
    from test_generate_build import _project as _plan_project

    from zerolag.builder import routes as builder_routes
    from zerolag.generate import build as build_mod

    seen: list[str] = []
    helpers: list[str | None] = []

    async def capture(
        app_, db, project, prd_version, slots=None, actor="owner", actor_user_id=None, **_kw
    ):
        seen.append(actor)
        helpers.append(actor_user_id)  # whose build counts toward the helper allowance
        raise build_mod.BuildConflict("captured")

    monkeypatch.setattr(builder_routes, "start_build", capture)
    owner, oid = await _login(app)
    pid = await _plan_project(app, oid)
    helper, hid = await _join(app, owner, pid)
    r = await helper.post(f"/api/projects/{pid}/approve", json={})
    assert r.status_code == 409, r.text
    assert seen == ["collaborator"] and helpers == [hid]


async def test_run_build_records_the_actor_on_the_version(app, monkeypatch):
    from zerolag.generate import build as build_mod

    async def fake_rebuild(app, state, slots):
        return None

    monkeypatch.setattr(build_mod, "_rebuild", fake_rebuild)
    _c, oid = await _login(app)
    pid = await _project(app, oid, status="approved")
    async with app.state.sessionmaker() as s:
        b = Build(project_id=pid, owner_id=oid, prd_version=1)
        s.add(b)
        await s.commit()
        bid = b.id
    await build_mod.run_build(app, pid, bid, {"prompt.md": "x"}, actor="collaborator")
    async with app.state.sessionmaker() as s:
        (change,) = await s.scalars(
            select(AgentChange).where(AgentChange.project_id == pid, AgentChange.kind == "version")
        )
    assert change.actor == "collaborator"


# --- the owner's limit stays theirs ------------------------------------------------------------

REFUSAL = "You've reached your daily spending limit of $1.00. It renews at 00:00 UTC."


async def test_collaborator_improvement_start_hides_the_owners_limit(app, monkeypatch):
    fr = FakeRuns(*FIXED)
    owner, oid, pid, _v2, _fb, _judge = await _setup(app, monkeypatch, fr)
    helper, _hid = await _join(app, owner, pid)
    await _spent(app, oid)
    r = await helper.post(_url(pid), json={})
    assert (r.status_code, r.json()) == (429, {"detail": OWNER_LIMIT_MESSAGE})
    r = await owner.post(_url(pid), json={})
    assert r.status_code == 429 and r.json()["detail"].startswith("You've reached")
    await owner.aclose()
    await helper.aclose()


async def test_collaborator_improvement_retry_hides_the_owners_limit(app, monkeypatch):
    owner, helper, oid, pid, _v2, iid = await _helper_improvement(app, monkeypatch, REGRESSED)
    await _spent(app, oid)
    r = await helper.post(_url(pid, f"/{iid}/retry"), json={})
    assert (r.status_code, r.json()) == (429, {"detail": OWNER_LIMIT_MESSAGE})
    r = await owner.post(_url(pid, f"/{iid}/retry"), json={})
    assert r.status_code == 429 and r.json()["detail"].startswith("You've reached")
    await owner.aclose()
    await helper.aclose()


async def test_stored_refusals_are_hidden_from_a_collaborator(app, kdb, monkeypatch):
    """A build's error, the owner's refused turns in the chat, a saved-test run's error and an
    improvement's error: a collaborator never sees the owner's amount or contact."""
    fr = FakeRuns(*FIXED)
    owner, oid, pid, v2, _fb, _judge = await _setup(app, monkeypatch, fr)
    helper, _hid = await _join(app, owner, pid)
    async with app.state.sessionmaker() as s:
        build = await s.scalar(
            select(Build).where(Build.project_id == pid).order_by(Build.created_at.desc()).limit(1)
        )
        build.error = REFUSAL
        project = await s.get(Project, pid)
        project.messages = [
            *project.messages,
            {"id": "msg_x", "role": "assistant", "text": REFUSAL},
        ]
        run = CaseRun(project_id=pid, owner_id=oid, version_number=1, status="failed")
        run.error = REFUSAL
        imp = Improvement(
            project_id=pid, owner_id=oid, status="failed", base_version_id=v2.id, error=REFUSAL
        )
        s.add_all([run, imp])
        await s.commit()
        rid, iid = run.id, imp.id
    for client, expected in ((helper, OWNER_LIMIT_MESSAGE), (owner, REFUSAL)):
        project = (await client.get(f"/api/projects/{pid}")).json()
        assert project["build"]["error"] == expected
        assert project["messages"][-1]["text"] == expected
        assert (await client.get(f"/api/projects/{pid}/build")).json()["error"] == expected
        got = (await client.get(f"/api/projects/{pid}/cases/runs/{rid}")).json()
        assert got["error"] == expected
        assert (await client.get(_url(pid, f"/{iid}"))).json()["error"] == expected
    await owner.aclose()
    await helper.aclose()


async def test_per_case_results_and_status_notes_hide_the_limit(app, kdb, monkeypatch):
    """A saved-test run's and an improvement's per-case results, and a feedback item's status
    note, can carry the owner's spending refusal: a collaborator reads the plain sentence."""
    from zerolag.assistant.runtime import seal
    from zerolag.feedback import store as fb_store

    fr = FakeRuns(*FIXED)
    owner, oid, pid, v2, _fb, _judge = await _setup(app, monkeypatch, fr)
    helper, _hid = await _join(app, owner, pid)
    settings = app.state.settings
    cases = [{"index": 0, "passed": False, "output": REFUSAL, "error": REFUSAL}]
    async with app.state.sessionmaker() as s:
        run = CaseRun(project_id=pid, owner_id=oid, version_number=1, status="failed")
        run.results_json = seal(cases, settings)
        imp = Improvement(
            project_id=pid, owner_id=oid, status="failed", base_version_id=v2.id, error=None
        )
        imp.results_ciphertext = seal(cases, settings)
        item = FeedbackItem(
            project_id=pid, owner_id=oid, source="owner", run_id="run_x", rating="down",
            content_ciphertext=fb_store.seal_content({"correction": "x"}, settings),
            status="received", status_note=REFUSAL,
        )  # fmt: skip
        s.add_all([run, imp, item])
        await s.commit()
        rid, iid = run.id, imp.id
    for client, hidden in ((helper, True), (owner, False)):
        seen = [
            (await client.get(f"/api/projects/{pid}/cases/runs/{rid}")).text,
            (await client.get(_url(pid, f"/{iid}"))).text,
            (await client.get(f"/api/projects/{pid}/feedback")).text,
        ]
        for text in seen:
            if hidden:
                assert OWNER_LIMIT_MESSAGE in text and "$1.00" not in text, text
            else:
                assert "$1.00" in text, text
    await owner.aclose()
    await helper.aclose()


# --- the owner's limit in a collaborator's Test and Activity views ----------------------------

SHARE_REFUSAL = (
    "Deployed agents have used their share of today's limit ($0.50). It renews at 00:00 UTC "
    "on 16 Dec (in 3 h 12 m). To raise it, contact admin@example.com."
)


def test_refusals_inside_other_text_are_hidden():
    from zerolag.proxy.limits import for_collaborator, json_for_collaborator

    wrapped = f"The model call failed (429): {REFUSAL}"
    assert for_collaborator(wrapped) == f"The model call failed (429): {OWNER_LIMIT_MESSAGE}"
    assert for_collaborator("All fine.") == "All fine."
    raw = json.dumps({"error": wrapped, "n": 1})
    assert json.loads(for_collaborator(raw))["error"].endswith(OWNER_LIMIT_MESSAGE)
    assert json_for_collaborator({"a": [SHARE_REFUSAL, 2]}) == {"a": [OWNER_LIMIT_MESSAGE, 2]}


async def test_collaborator_test_run_at_the_owners_cap_hides_the_limit(
    app,
    upstream_mock,
    fake_target,
    agents,  # noqa: F811
):
    from test_runtime_preview import Upstream as PreviewUpstream
    from test_runtime_preview import _ready_project

    PreviewUpstream(upstream_mock)
    owner, oid = await _login(app)
    pid, _bid = await _ready_project(app, oid)
    helper, _hid = await _join(app, owner, pid)
    assert (await helper.post(f"/api/projects/{pid}/preview", json={})).status_code == 200
    await _spent(app, oid)
    seen = await helper.post(f"/api/projects/{pid}/preview/runs", json={"input": "refund"})
    assert OWNER_LIMIT_MESSAGE in seen.text, seen.text
    assert "$" not in seen.text
    mine = await owner.post(f"/api/projects/{pid}/preview/runs", json={"input": "refund"})
    assert "$1.00" in mine.text and OWNER_LIMIT_MESSAGE not in mine.text
    await owner.aclose()
    await helper.aclose()


async def test_collaborator_activity_and_task_events_hide_the_limit(
    app,
    task_agent,  # noqa: F811
):
    from test_runtime_preview import task_preview_containers

    with task_preview_containers():  # the stub task agent answers in a container
        await _collaborator_task_events(app, task_agent)


async def _collaborator_task_events(app, agent) -> None:
    from test_runtime_activity import sse, task_dict
    from test_runtime_preview import _ready_task_project

    owner, oid = await _login(app)
    pid, _ = await _ready_task_project(app, oid)
    helper, _hid = await _join(app, owner, pid)
    failed = f"The model call failed (429): {SHARE_REFUSAL}"
    agent.tasks = [task_dict(1, status="failed", error=failed)]
    agent.events = sse([(1, "error", json.dumps({"error": failed}))])
    assert (await owner.post(f"/api/projects/{pid}/preview", json={})).status_code == 200
    paths = (
        f"/api/projects/{pid}/tasks",
        f"/api/projects/{pid}/tasks/task_1",
        f"/api/projects/{pid}/preview/tasks/task_1",
        f"/api/projects/{pid}/preview/tasks/task_1/events",
    )
    for path in paths:
        seen = await helper.get(path)
        assert seen.status_code == 200, (path, seen.text)
        assert OWNER_LIMIT_MESSAGE in seen.text and "$0.50" not in seen.text, (path, seen.text)
        assert "admin@example.com" not in seen.text
        mine = await owner.get(path)
        assert "$0.50" in mine.text, (path, mine.text)
    await owner.aclose()
    await helper.aclose()


async def test_message_and_approve_replies_carry_access(app, kdb, monkeypatch, upstream_mock):
    from test_generate_build import _project as _plan_project

    from zerolag.builder import routes as builder_routes

    async def no_build(
        app_, db, project, prd_version, slots=None, actor="owner", actor_user_id=None, **_kw
    ):
        return None

    monkeypatch.setattr(builder_routes, "start_build", no_build)
    Script(upstream_mock, *[_msg([tool("ask_question", QUESTION)]) for _ in range(2)])
    owner, oid = await _login(app)
    pid = await _plan_project(app, oid)
    helper, _hid = await _join(app, owner, pid)
    owner_email = await _email(app, oid)
    for client, role in ((owner, "owner"), (helper, "collaborator")):
        want = {"role": role, "ownerEmail": owner_email}
        r = await client.post(f"/api/projects/{pid}/messages", json={"text": "Hello"})
        assert r.status_code == 200, r.text
        assert r.json()["access"] == want
        assert (await client.get(f"/api/projects/{pid}")).json() == r.json()
        r = await client.post(f"/api/projects/{pid}/approve", json={})
        assert r.status_code == 200, r.text
        assert r.json()["access"] == want
