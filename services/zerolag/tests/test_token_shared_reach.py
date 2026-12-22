"""Level 10 plan 2b, Task 4: a personal token reaches the agents shared with its person, at
that person's level and never more. "All agents" takes in what is shared at call time; an
explicit list reaches only what it names; a withdrawn share is gone on the next call; the
sharing owner's other agents are never listed or named; outside addresses stay owner-only."""

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import select
from test_builder_loop import QUESTION, Script, _msg, text, tool
from test_coeditor_access import _colleague, _share
from test_employees import _employee
from test_generate_build import _login, _project
from test_handoffs_members import _agent
from test_outside_routes import _auth
from test_personal_tokens import _make
from test_public_api_agents import _version

from zerolag.accounts.models import User
from zerolag.builder.models import PrdVersion, Project
from zerolag.orgs import shares
from zerolag.orgs.models import Share
from zerolag.outside import tokens
from zerolag.outside.keys import OutsideRefused
from zerolag.proxy.limits import OWNER_LIMIT_MESSAGE
from zerolag.proxy.tokens import ModelToken

NOT_FOUND = {"detail": "That agent wasn't found."}
TOO_LOW = 403


@pytest.fixture(autouse=True)
def _key(app, kdb):
    """A key (sealed cases) and the knowledge tables (a shared agent's views hide the owner's
    knowledge names)."""
    app.state.settings = app.state.settings.model_copy(
        update={"zerolag_secret_key": SecretStr(Fernet.generate_key().decode())}
    )


async def _world(app) -> dict:
    """An owner with three agents: `edited` (a co-editor share to the colleague), `used` (a use
    share to the organisation) and `secret` (shared with nobody), plus the colleague's own."""
    owner, oid = await _login(app)
    edited = await _project(app, oid, status="ready", name="Edited bot")
    used = await _project(app, oid, status="ready", name="Used bot")
    secret = await _project(app, oid, status="ready", name="Secret bot")
    for pid in (edited, used, secret):
        await _version(app, pid, oid)
    colleague, cid = await _colleague(app, owner)
    await _share(app, edited, cid)
    await _share(app, used, cid, "use")
    own = await _project(app, cid, status="ready", name="Own bot")
    return {
        "owner": owner,
        "oid": oid,
        "colleague": colleague,
        "cid": cid,
        "edited": edited,
        "used": used,
        "secret": secret,
        "own": own,
    }


async def _ids(client, h) -> list[str]:
    r = await client.get("/v1/agents", headers=h)
    assert r.status_code == 200, r.text
    return [a["id"] for a in r.json()["agents"]]


async def test_all_agents_token_reaches_shared_at_level(app, client):
    w = await _world(app)
    _t, plain = await _make(app, w["cid"], permissions=["read", "build", "deploy", "admin"])
    h = _auth(plain)
    assert set(await _ids(client, h)) == {w["own"], w["edited"], w["used"]}
    me = (await client.get("/v1/me", headers=h)).json()
    assert {a["id"] for a in me["reach"]["agents"]} == {w["own"], w["edited"], w["used"]}

    # an agent shared for use: there, but nothing of its workspace
    assert (await client.get(f"/v1/agents/{w['used']}", headers=h)).status_code == 200
    for path in ("plan", "versions", "tests", "feedback", "improvements/latest"):
        r = await client.get(f"/v1/agents/{w['used']}/{path}", headers=h)
        assert r.status_code == TOO_LOW, (path, r.text)
    # an agent they co-edit: its workspace, but not the owner's own things
    for path in ("", "/plan", "/versions", "/tests", "/feedback"):
        r = await client.get(f"/v1/agents/{w['edited']}{path}", headers=h)
        assert r.status_code == 200, (path, r.text)
    for path in ("/runs", "/tasks", "/autonomy", "/deployment"):
        r = await client.get(f"/v1/agents/{w['edited']}{path}", headers=h)
        assert r.status_code == TOO_LOW, (path, r.text)
    # their own agent: everything, as before
    for path in ("/plan", "/autonomy", "/deployment"):
        r = await client.get(f"/v1/agents/{w['own']}{path}", headers=h)
        assert r.status_code == 200, (path, r.text)
    # the agent nobody shared: not there at all
    r = await client.get(f"/v1/agents/{w['secret']}", headers=h)
    assert (r.status_code, r.json()) == (404, NOT_FOUND)


async def test_use_share_token_cannot_build_or_change_403(app, client):
    w = await _world(app)
    _t, plain = await _make(app, w["cid"], permissions=["read", "build", "deploy", "admin"])
    h = _auth(plain)
    pid = w["used"]
    calls = [
        ("POST", f"/v1/agents/{pid}/messages", {"message": "Make it friendlier"}),
        ("POST", f"/v1/agents/{pid}/plan/approve", {}),
        ("POST", f"/v1/agents/{pid}/tests", {"case": {"input": "Hi", "checks": []}}),
        ("POST", f"/v1/agents/{pid}/tests/runs", {}),
        ("POST", f"/v1/agents/{pid}/feedback", {"run_id": "r1", "rating": "down"}),
        ("POST", f"/v1/agents/{pid}/improvements", None),
        ("POST", f"/v1/agents/{pid}/preview", None),
        ("POST", f"/v1/agents/{pid}/versions/revert", {"version": 1}),
        ("PUT", f"/v1/agents/{pid}/can-ask", {"member_ids": []}),
        ("POST", f"/v1/agents/{pid}/deploy", None),
        ("PUT", f"/v1/agents/{pid}/autonomy", {"mode": "off"}),
    ]
    for method, url, body in calls:
        r = await client.request(method, url, json=body, headers=h)
        assert r.status_code == TOO_LOW, (url, r.text)
        assert "detail" in r.json() and pid not in r.text
    async with app.state.sessionmaker() as s:  # nothing was spent or started
        assert (
            await s.scalars(select(ModelToken).where(ModelToken.owner_id == w["cid"]))
        ).all() == []


async def test_edit_share_token_can_build(app, client, upstream_mock):
    w = await _world(app)
    t, plain = await _make(app, w["cid"], permissions=["read", "build", "deploy", "admin"])
    h = _auth(plain)
    pid = w["edited"]
    async with app.state.sessionmaker() as s:
        (await s.get(Project, pid)).status = "prd"  # the plan is still being talked over
        await s.commit()
    Script(upstream_mock, _msg([text("Who will use it?"), tool("ask_question", QUESTION)]))
    r = await client.post(f"/v1/agents/{pid}/messages", json={"message": "Hi"}, headers=h)
    assert r.status_code == 202, r.text
    url = f"/v1/agents/{pid}/turns/{r.json()['id']}"
    for _ in range(500):
        done = (await client.get(url, headers=h)).json()
        if done["status"] in ("done", "failed"):
            break
        await asyncio.sleep(0.01)
    assert done["status"] == "done" and done["error"] is None, done
    async with app.state.sessionmaker() as s:
        theirs = (await s.scalars(select(ModelToken).where(ModelToken.purpose == "builder"))).all()
        project = await s.get(Project, pid)
        colleague = await s.get(User, w["cid"])
    # the token's person pays, on the token, as a co-editor does (no helper allowance)
    assert [(m.owner_id, m.personal_token_id, m.actor_user_id) for m in theirs] == [
        (w["cid"], t.id, None)
    ]
    said = [m for m in project.messages if m["role"] == "user"][-1]
    assert said["author"] == colleague.email  # who wrote it, as a co-editor's message
    # what stays the owner's: deploying, autonomy, Can ask, revert
    for method, path, body in (
        ("POST", "/deploy", None),
        ("PUT", "/autonomy", {"mode": "off"}),
        ("PUT", "/can-ask", {"member_ids": []}),
        ("POST", "/versions/revert", {"version": 1}),
        ("POST", "/connections/requests", {"app": "gmail"}),
    ):
        r = await client.request(method, f"/v1/agents/{pid}{path}", json=body, headers=h)
        assert r.status_code == TOO_LOW, (path, r.text)


async def test_explicit_list_token_reaches_only_listed(app, client):
    w = await _world(app)
    other = await _project(app, w["oid"], status="ready", name="Other shared bot")
    await _share(app, other, w["cid"])
    # a token's list may name agents shared with its person, never anyone else's
    _t, plain = await _make(
        app, w["cid"], permissions=["read", "build"], all_agents=False, project_ids=[w["edited"]]
    )
    with pytest.raises(OutsideRefused):
        await _make(app, w["cid"], all_agents=False, project_ids=[w["secret"]])
    r = await w["colleague"].post(
        "/api/personal-tokens",
        json={"name": "Laptop", "permissions": ["read"], "project_ids": [w["edited"], other]},
    )
    assert r.status_code == 201, r.text
    r = await w["colleague"].post(
        "/api/personal-tokens",
        json={"name": "Laptop", "permissions": ["read"], "project_ids": [w["secret"]]},
    )
    assert r.status_code == 422, r.text

    h = _auth(plain)
    assert await _ids(client, h) == [w["edited"]]
    assert (await client.get(f"/v1/agents/{w['edited']}/plan", headers=h)).status_code == 200
    for pid in (other, w["used"], w["own"], w["secret"]):
        r = await client.get(f"/v1/agents/{pid}", headers=h)
        assert (r.status_code, r.json()) == (404, NOT_FOUND), pid


async def test_withdrawn_share_drops_token_reach_next_call(app, client):
    w = await _world(app)
    _t, plain = await _make(
        app, w["cid"], permissions=["read", "build"], all_agents=False, project_ids=[w["edited"]]
    )
    h = _auth(plain)
    assert (await client.get(f"/v1/agents/{w['edited']}/plan", headers=h)).status_code == 200
    async with app.state.sessionmaker() as s:
        owner = await s.get(User, w["oid"])
        share = await s.scalar(select(Share).where(Share.thing_id == w["edited"]))
        await shares.withdraw(s, owner, share.id)
        await s.commit()
    r = await client.get(f"/v1/agents/{w['edited']}/plan", headers=h)
    assert (r.status_code, r.json()) == (404, NOT_FOUND)
    assert await _ids(client, h) == []
    # the builder's reach goes with it
    async with app.state.sessionmaker() as s:
        assert await tokens.limited_reach(s, _t.id) == set()


async def test_token_never_lists_owners_other_agents(app, client, upstream_mock):
    w = await _world(app)
    t, plain = await _make(app, w["cid"], permissions=["read", "build"])
    h = _auth(plain)
    listed = (await client.get("/v1/agents", headers=h)).text
    assert w["secret"] not in listed and "Secret bot" not in listed

    # a lead the colleague co-edits, whose plan already names one of the owner's other agents
    async with app.state.sessionmaker() as s:
        owner = SimpleNamespace(id=w["oid"])
        far = await _agent(s, owner, "chat", "running", "Faraway")
        near = await _agent(s, owner, "chat", "running", "Nearby")
        lead = Project(owner_id=w["oid"], title="Lead", prompt="A team", status="prd")
        s.add(lead)
        await s.flush()
        team = {"members": [{"role": "r", "why": "w", "agentId": far}], "how": "h"}
        s.add(
            PrdVersion(
                project_id=lead.id,
                owner_id=w["oid"],
                version=1,
                data={"template": "employee", "name": "Lead", "team": team},
            )
        )
        await s.commit()
        lead_id = lead.id
    await _share(app, lead_id, w["cid"])
    await _share(app, near, w["cid"])
    async with app.state.sessionmaker() as s:
        reach = await tokens.limited_reach(s, t.id)
    assert reach is not None and lead_id in reach and near in reach and far not in reach

    script = Script(
        upstream_mock, _msg([tool("list_agents", {})]), _msg([text("Done.")], "end_turn")
    )
    r = await client.post(f"/v1/agents/{lead_id}/messages", json={"message": "Who?"}, headers=h)
    assert r.status_code == 202, r.text
    url = f"/v1/agents/{lead_id}/turns/{r.json()['id']}"
    for _ in range(500):
        done = (await client.get(url, headers=h)).json()
        if done["status"] in ("done", "failed"):
            break
        await asyncio.sleep(0.01)
    assert done["status"] == "done", done
    second = str(script.bodies[1]["messages"])
    assert far not in second and "Faraway" not in second
    assert w["secret"] not in second and "Secret bot" not in second


async def test_outside_addresses_stay_owner_only(app, client):
    owner, oid = await _login(app)
    employee = await _employee(app, oid)
    _person, cid = await _colleague(app, owner)
    await _share(app, employee.project_id, cid)
    _t, plain = await _make(app, cid, permissions=["read", "use"])
    h = _auth(plain)
    # the shared employee is in the token's reach for reading ...
    assert employee.project_id in await _ids(client, h)
    # ... but never at its outside addresses: no tasks over /v1, no MCP or REST use
    _o, owners = await _make(app, oid, permissions=["use"])
    (mine,) = (await client.get("/v1/employees", headers=_auth(owners))).json()["employees"]
    r = await client.get("/v1/employees", headers=h)
    assert r.status_code == 200 and r.json()["employees"] == []
    url = f"/v1/employees/{mine['name']}/tasks"
    r = await client.post(url, json={"input": "Hi"}, headers=h)
    assert r.status_code == 404, r.text
    async with app.state.sessionmaker() as s:
        token = await tokens.authenticate(s, plain, datetime.now(UTC))
        assert not tokens.can_use(token, oid, employee.project_id)
        assert await tokens.reachable(s, token) == []


async def test_a_coeditors_request_is_theirs_to_answer(app):
    """A co-editor's token asks (Confirm risky actions): the co-editor answers it, and its
    executor acts as a co-editor, decided again then. Kinds that need the owner never are
    answerable on a shared agent, and a withdrawn share leaves the request unanswerable."""
    from zerolag.public_api import core, requests

    w = await _world(app)
    t, _plain = await _make(app, w["cid"], permissions=["build"])
    seen: list[tuple] = []

    async def executor(app_, person, project, pin, payload):
        async with app_.state.sessionmaker() as db:
            access = await core.person_access(db, person, project, "edit")
            seen.append((access.role, access.owner.id, access.person.id, access.personal_token_id))
        return {}

    async def stale(db, project, pin, payload):
        return False

    requests.register("t_edit", executor, stale, edit=True)
    requests.register("t_owner", executor, stale)
    try:
        async with app.state.sessionmaker() as s:
            project = await s.get(Project, w["edited"])
            token = await s.get(type(t), t.id)
            asked = {
                call: (await requests.create(s, token, call, project, "Do it", {}, {})).id
                for call in ("t_edit", "t_owner")
            }
            later = (await requests.create(s, token, "t_edit", project, "Again", {}, {})).id
            await s.commit()
            colleague = await s.get(User, w["cid"])
        done = await requests.decide(app, colleague, asked["t_edit"], True)
        assert done.status == "approved", done.error
        assert seen == [("editor", w["oid"], w["cid"], None)]
        with pytest.raises(OutsideRefused) as e:
            await requests.decide(app, colleague, asked["t_owner"], True)
        assert e.value.status == 404
        async with app.state.sessionmaker() as s:
            owner = await s.get(User, w["oid"])
            share = await s.scalar(select(Share).where(Share.thing_id == w["edited"]))
            await shares.withdraw(s, owner, share.id)
            await s.commit()
        assert (await requests.decide(app, colleague, later, True)).status == "stale"
        assert len(seen) == 1
    finally:
        for call in ("t_edit", "t_owner"):
            requests.EXECUTORS.pop(call, None)
            requests._STALE.pop(call, None)
            requests._EDIT.discard(call)


async def test_a_coeditors_token_keeps_an_improvement_as_theirs(app, client, monkeypatch):
    """A co-editor's token keeps an improvement: it is released by "editor" (never as the
    owner's), and its Changes line says a token did it, naming the co-editor."""
    from test_improve_api import _reviewed

    from zerolag.improve.models import Improvement
    from zerolag.versions.models import AgentChange

    c, _oid, pid, _v2, iid, _ids, _fr = await _reviewed(app, monkeypatch)
    _editor, eid = await _colleague(app, c)
    await _share(app, pid, eid)
    _t, plain = await _make(app, eid, permissions=["build"], confirm_risky=False)
    r = await client.post(
        f"/v1/agents/{pid}/improvements/{iid}/keep", json={}, headers=_auth(plain)
    )
    assert r.status_code == 200, r.text
    async with app.state.sessionmaker() as s:
        row = await s.get(Improvement, iid)
        line = await s.scalar(
            select(AgentChange)
            .where(AgentChange.project_id == pid)
            .order_by(AgentChange.created_at.desc())
            .limit(1)
        )
    assert row.released_by == "editor"
    assert (line.actor, line.actor_id) == ("token", eid)


async def test_a_shared_agents_build_error_never_shows_the_owners_limit(app, client):
    """The owner's build stopped on their spending limit: a token on the shared agent (use or
    edit level) reads the plain sentence, never the owner's amount or when it renews."""
    from zerolag.generate.models import Build

    w = await _world(app)
    refusal = "You've reached your daily spending limit of $1.00. It renews at 00:00 UTC."
    async with app.state.sessionmaker() as s:
        for pid in (w["edited"], w["used"]):
            s.add(
                Build(
                    project_id=pid,
                    owner_id=w["oid"],
                    prd_version=1,
                    status="build_failed",
                    error=refusal,
                )
            )
        await s.commit()
    _t, plain = await _make(app, w["cid"], permissions=["read", "build"])
    h = _auth(plain)
    for path in (
        f"/v1/agents/{w['used']}",
        f"/v1/agents/{w['edited']}",
        f"/v1/agents/{w['edited']}/plan",
    ):
        r = await client.get(path, headers=h)
        assert r.status_code == 200, (path, r.text)
        assert "$1.00" not in r.text and "renews" not in r.text, (path, r.text)
    body = (await client.get(f"/v1/agents/{w['used']}", headers=h)).json()
    assert body["build"]["error"] == OWNER_LIMIT_MESSAGE
    # the owner's own token still reads it whole
    _o, owners = await _make(app, w["oid"], permissions=["read"])
    r = await client.get(f"/v1/agents/{w['used']}", headers=_auth(owners))
    assert r.json()["build"]["error"] == refusal


async def test_a_request_whose_share_dropped_is_declined(app):
    """A co-editor asked, then the share went below edit: answering it ends it as stale with a
    plain sentence (never left pending), and nothing runs."""
    from zerolag.public_api import requests

    w = await _world(app)
    t, _plain = await _make(app, w["cid"], permissions=["build"])
    ran: list = []

    async def executor(app_, person, project, pin, payload):
        ran.append(project.id)
        return {}

    async def stale(db, project, pin, payload):
        return False

    requests.register("t_edit2", executor, stale, edit=True)
    try:
        async with app.state.sessionmaker() as s:
            project = await s.get(Project, w["edited"])
            token = await s.get(type(t), t.id)
            asked = (await requests.create(s, token, "t_edit2", project, "Do it", {}, {})).id
            owner = await s.get(User, w["oid"])
            share = await s.scalar(select(Share).where(Share.thing_id == w["edited"]))
            await shares.withdraw(s, owner, share.id)
            await s.commit()
            colleague = await s.get(User, w["cid"])
        done = await requests.decide(app, colleague, asked, True)
        assert (done.status, done.error) == ("stale", requests.NOT_SHARED)
        assert ran == []
    finally:
        requests.EXECUTORS.pop("t_edit2", None)
        requests._STALE.pop("t_edit2", None)
        requests._EDIT.discard("t_edit2")
