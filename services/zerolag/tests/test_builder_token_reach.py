"""Build from your own AI tool, plan 3, Task 6 (plan 2's leftovers): a builder turn a personal
token with limited reach started sees and uses only the agents in that reach, the members it
drafts join that reach, and the token's direct work (a team approval, keeping an improvement,
reverting) is recorded as "token", never as the owner's own."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import select
from test_builder_employees import employee_prd
from test_builder_loop import Script, _msg, text, tool
from test_generate_build import _login, settle
from test_handoffs_members import _agent
from test_improve_api import _reviewed
from test_level8_watch import _agent as _watched_agent
from test_level8_watch import _autonomy, _event, _released, _watches
from test_outside_routes import _auth
from test_personal_tokens import _make
from test_team_build import FakeBuilds, _ids, _tb, _team_lead
from test_team_builder_tools import _io, _new, _reuse, _team
from test_versions import _two_versions_with_files

from zerolag.autonomy import store as autonomy_store
from zerolag.autonomy import watch
from zerolag.autonomy.models import DeployEvent
from zerolag.builder.loop import run_turn
from zerolag.builder.models import Project
from zerolag.builder.prd import TeamPlan
from zerolag.builder.tools import dispatch
from zerolag.generate import build as build_mod
from zerolag.improve.models import Improvement
from zerolag.outside.models import PersonalToken
from zerolag.teams import MEMBER_NOT_FOUND
from zerolag.teams.drafts import check_team, drafts_of, usable_agents
from zerolag.versions import store as versions_store
from zerolag.versions.models import AgentChange


@pytest.fixture(autouse=True)
def _key(app):
    app.state.settings = app.state.settings.model_copy(
        update={"zerolag_secret_key": SecretStr(Fernet.generate_key().decode())}
    )


@pytest.fixture
def fake(app, monkeypatch):
    f = FakeBuilds(app)
    monkeypatch.setattr(build_mod, "run_build", f)
    return f


async def _world(app) -> tuple[str, str, str, str]:
    """(owner, lead, the agent in reach, the agent out of reach)."""
    _c, oid = await _login(app)
    await _c.aclose()
    async with app.state.sessionmaker() as db:
        lead = Project(owner_id=oid, title="Lead", prompt="A research team", status="conversing")
        db.add(lead)
        await db.flush()
        near = await _agent(db, SimpleNamespace(id=oid), "chat", "running", "Near")
        far = await _agent(db, SimpleNamespace(id=oid), "chat", "running", "Far")
        await db.commit()
        return oid, lead.id, near, far


async def _turn(app, project_id: str, text_: str, token_id: str | None = None) -> Project:
    async with app.state.sessionmaker() as s:
        p = await s.get(Project, project_id)
        return await run_turn(app, s, p, text_, personal_token_id=token_id)


def _results(project: Project) -> list[str]:
    return [
        b["content"]
        for m in project.transcript
        if m["role"] == "user" and isinstance(m["content"], list)
        for b in m["content"]
        if b.get("type") == "tool_result"
    ]


async def _token(app, token_id: str) -> PersonalToken:
    async with app.state.sessionmaker() as s:
        return await s.get(PersonalToken, token_id)


# --- reach in the builder ----------------------------------------------------------------


async def test_a_limited_tokens_turn_lists_only_agents_in_reach(app, upstream_mock):
    oid, lead, near, far = await _world(app)
    t, _plain = await _make(
        app, oid, permissions=["build"], all_agents=False, project_ids=[lead, near]
    )
    Script(upstream_mock, _msg([tool("list_agents", {})]), _msg([text("Done.")], "end_turn"))
    project = await _turn(app, lead, "Which agents can join?", t.id)
    (listed,) = _results(project)
    assert near in listed and far not in listed

    # the Studio's own turn still lists every agent
    Script(upstream_mock, _msg([tool("list_agents", {})]), _msg([text("Done.")], "end_turn"))
    project = await _turn(app, lead, "And now?")
    listed = _results(project)[-1]
    assert near in listed and far in listed


async def test_a_limited_tokens_turn_hides_earlier_agent_lists(app, upstream_mock):
    oid, lead, near, far = await _world(app)
    Script(upstream_mock, _msg([tool("list_agents", {})]), _msg([text("Done.")], "end_turn"))
    await _turn(app, lead, "Which agents can join?")  # the owner's, in the Studio
    t, _plain = await _make(app, oid, permissions=["build"], all_agents=False, project_ids=[lead])
    script = Script(upstream_mock, _msg([text("Hello.")], "end_turn"))
    await _turn(app, lead, "Hello", t.id)
    (body,) = script.bodies
    assert far not in str(body["messages"]) and near not in str(body["messages"])

    # a token for all agents sees the conversation as it is
    t2, _plain = await _make(app, oid, permissions=["build"])
    script = Script(upstream_mock, _msg([text("Hello.")], "end_turn"))
    await _turn(app, lead, "Hello again", t2.id)
    assert far in str(script.bodies[0]["messages"])


async def test_dispatch_with_reach_lists_and_accepts_only_agents_in_reach(app):
    oid, lead_id, near, far = await _world(app)
    reach = {lead_id, near}
    async with app.state.sessionmaker() as db:
        lead = await db.get(Project, lead_id)
        out = await dispatch("list_agents", {}, db=db, project=lead, app=app, reach=reach)
        assert near in out.result and far not in out.result
        everyone = await dispatch("list_agents", {}, db=db, project=lead, app=app)
        assert near in everyone.result and far in everyone.result
        assert [m.project_id for m in await usable_agents(db, oid, lead_id, reach)] == [near]

        plan = employee_prd(team=_team(_reuse(far)))
        out = await dispatch("submit_prd", plan, db=db, project=lead, app=app, reach=reach)
        assert out.is_error and out.result == MEMBER_NOT_FOUND
        plan = employee_prd(team=_team(_reuse(near)))
        out = await dispatch("submit_prd", plan, db=db, project=lead, app=app, reach=reach)
        assert not out.is_error, out.result
        await db.commit()


async def test_check_team_with_reach_refuses_an_agent_out_of_reach(app):
    oid, lead, near, far = await _world(app)
    team = TeamPlan.model_validate(_team(_reuse(near), _reuse(far)))
    async with app.state.sessionmaker() as db:
        assert await check_team(db, oid, lead, team) is None
        assert await check_team(db, oid, lead, team, {lead, near}) == MEMBER_NOT_FOUND
        assert await check_team(db, oid, lead, team, {lead, near, far}) is None


async def test_members_a_limited_tokens_turn_drafts_join_its_reach(app, upstream_mock):
    oid, lead, _near, _far = await _world(app)
    t, _plain = await _make(app, oid, permissions=["build"], all_agents=False, project_ids=[lead])
    Script(
        upstream_mock,
        _msg([tool("submit_member_plan", {"key": "writer", "plan": _io("Writer")})]),
        _msg([text("Drafted.")], "end_turn"),
    )
    await _turn(app, lead, "Add a writer", t.id)
    async with app.state.sessionmaker() as db:
        drafts = await drafts_of(db, lead)
    assert list(drafts) == ["writer"]
    assert (await _token(app, t.id)).project_ids == [lead, drafts["writer"].id]

    # a token for all agents reaches it already: its list stays empty
    t2, _plain = await _make(app, oid, permissions=["build"])
    Script(
        upstream_mock,
        _msg([tool("submit_member_plan", {"key": "checker", "plan": _io("Checker")})]),
        _msg([text("Drafted.")], "end_turn"),
    )
    await _turn(app, lead, "Add a checker", t2.id)
    assert (await _token(app, t2.id)).project_ids == []


# --- the team approval -------------------------------------------------------------------


async def test_a_limited_tokens_approval_refuses_a_member_out_of_reach(app, client, fake):
    c, oid = await _login(app)
    async with app.state.sessionmaker() as db:
        far = await _agent(db, SimpleNamespace(id=oid), "chat", "running", "Far")
        await db.commit()
    lead = await _team_lead(app, oid, [_reuse(far), _new("a")], {"a": _io("Writer")})
    writer = (await _ids(app, lead))["a"]
    t, plain = await _make(
        app,
        oid,
        permissions=["build"],
        all_agents=False,
        project_ids=[lead, writer],
        confirm_risky=False,
    )
    r = await client.post(f"/v1/agents/{lead}/plan/approve", headers=_auth(plain))
    assert r.status_code == 409 and r.json() == {"detail": MEMBER_NOT_FOUND}
    await settle()
    assert fake.order == [] and await _tb(app, lead) is None

    # with the agent in its reach, the same approval builds the team
    async with app.state.sessionmaker() as db:
        row = await db.get(PersonalToken, t.id)
        row.project_ids = [*row.project_ids, far]
        await db.commit()
    r = await client.post(f"/v1/agents/{lead}/plan/approve", headers=_auth(plain))
    assert r.status_code == 200, r.text
    await settle()
    assert (await _tb(app, lead)).status == "ready"
    await c.aclose()


async def _version_actors(app, *pids: str) -> dict[str, list[str]]:
    async with app.state.sessionmaker() as db:
        rows = await db.scalars(
            select(AgentChange).where(
                AgentChange.project_id.in_(pids), AgentChange.kind == "version"
            )
        )
        out: dict[str, list[str]] = {}
        for row in rows:
            out.setdefault(row.project_id, []).append(row.actor)
        return out


async def test_a_tokens_direct_team_approval_is_the_tokens(app, client, fake):
    c, oid = await _login(app)
    lead = await _team_lead(
        app, oid, [_new("a"), _new("e")], {"a": _io("Writer"), "e": employee_prd(name="Res")}
    )
    ids = await _ids(app, lead)
    _t, plain = await _make(app, oid, permissions=["build"], confirm_risky=False)
    r = await client.post(f"/v1/agents/{lead}/plan/approve", headers=_auth(plain))
    assert r.status_code == 200, r.text
    await settle()
    assert (await _tb(app, lead)).status == "ready"
    actors = await _version_actors(app, lead, ids["a"], ids["e"])
    assert actors == {lead: ["token"], ids["a"]: ["token"], ids["e"]: ["token"]}

    # the Studio's approval stays the owner's
    lead2 = await _team_lead(app, oid, [_new("b")], {"b": _io("Checker")})
    b = (await _ids(app, lead2))["b"]
    r = await c.post(f"/api/projects/{lead2}/approve", json={})
    assert r.status_code == 200, r.text
    await settle()
    assert await _version_actors(app, lead2, b) == {lead2: ["owner"], b: ["owner"]}
    await c.aclose()


# --- keep and revert ---------------------------------------------------------------------


async def test_a_tokens_direct_keep_is_the_tokens(app, client, monkeypatch):
    _c, oid, pid, v2, iid, _ids, _fr = await _reviewed(app, monkeypatch)
    _t, plain = await _make(app, oid, permissions=["build"], confirm_risky=False)
    r = await client.post(f"/v1/agents/{pid}/improvements/{iid}/keep", headers=_auth(plain))
    assert r.status_code == 200, r.text
    async with app.state.sessionmaker() as db:
        change = await db.scalar(
            select(AgentChange).where(
                AgentChange.project_id == pid, AgentChange.version_number == v2.number + 1
            )
        )
        row = await db.get(Improvement, iid)
    assert (change.kind, change.actor, change.reason) == ("version", "token", None)
    assert (row.status, row.released_by) == ("approved", "owner")  # the owner's side
    await _c.aclose()


async def test_the_studios_keep_stays_the_owners(app, monkeypatch):
    c, _oid, pid, v2, iid, _ids, _fr = await _reviewed(app, monkeypatch)
    r = await c.post(f"/api/projects/{pid}/improvements/{iid}/approve", json={})
    assert r.status_code == 200, r.text
    async with app.state.sessionmaker() as db:
        change = await db.scalar(
            select(AgentChange).where(
                AgentChange.project_id == pid, AgentChange.version_number == v2.number + 1
            )
        )
    assert change.actor == "owner"
    await c.aclose()


async def test_a_tokens_direct_revert_is_the_tokens(app, client):
    c, oid = await _login(app)
    pid, _b1, _b2, _versions = await _two_versions_with_files(app, oid)
    _t, plain = await _make(app, oid, permissions=["build"], confirm_risky=False)
    r = await client.post(
        f"/v1/agents/{pid}/versions/revert", json={"version": 1}, headers=_auth(plain)
    )
    assert r.status_code == 200, r.text
    async with app.state.sessionmaker() as db:
        change = await db.scalar(
            select(AgentChange).where(AgentChange.project_id == pid, AgentChange.kind == "revert")
        )
    assert (change.actor, change.summary, change.reason) == ("token", "Reverted to v1.", None)
    await c.aclose()


async def test_a_tokens_revert_undoes_a_watched_release_as_the_owners_does(app, client):
    pid, owner, _b1, _b2 = await _watched_agent(app)
    async with app.state.sessionmaker() as s:
        row = await autonomy_store.ensure_row(s, pid, owner)
        row.standing, row.clean_releases = "automatic", 4
        await s.commit()
    released = datetime.now(UTC) - timedelta(hours=3)
    await _released(app, pid, owner, released)
    await watch.advance(app, pid, datetime.now(UTC))
    _t, plain = await _make(app, owner, permissions=["build"], confirm_risky=False)
    r = await client.post(
        f"/v1/agents/{pid}/versions/revert", json={"version": 1}, headers=_auth(plain)
    )
    assert r.status_code == 200, r.text
    (w,) = await _watches(app, pid)
    assert (w.stage, w.outcome) == ("closed", "undone")
    row = await _autonomy(app, pid)
    assert (row.standing, row.clean_releases) == ("suggest", 0)


async def test_a_tokens_revert_onto_a_rules_version_is_a_persons_move(app):
    """A revert onto a rules version is watched as a person's move (never undone), whether
    the owner or their token made it."""
    for actor in ("owner", "token"):
        pid, owner, _b1, _b2 = await _watched_agent(app)
        now = datetime.now(UTC)
        await _event(app, pid, owner, 1, now - timedelta(days=10))
        async with app.state.sessionmaker() as s:
            await versions_store.record_change(
                s, pid, owner, "revert", "Reverted to v2.", 2, actor=actor
            )
            await s.commit()
        await _event(app, pid, owner, 2, now + timedelta(seconds=1), actor=actor)
        async with app.state.sessionmaker() as s:
            event = await s.scalar(
                select(DeployEvent).where(
                    DeployEvent.project_id == pid, DeployEvent.version_number == 2
                )
            )
            opened = await watch.open_for_event(s, event)
            await s.commit()
        assert opened is not None and opened.kind == "owner", actor
