"""Co-editors on agent routes: they work on the agent as collaborators do (and may put an AI
employee's plan live), get "not found" on the owner-only routes, and never see the owner's
private things: usage, real runs, other lists, or feedback on runs they didn't rate."""

import asyncio
import json
from uuid import uuid4

import pytest
from sqlalchemy import select
from test_builder_loop import QUESTION, Script, _msg, tool
from test_generate_build import _login
from test_runtime_preview import _ready_project
from test_sharing_routes import _join
from test_sharing_routes_open import (
    ALLOWED,
    NEW_CASE,
    OUTSIDE,
    OWNER_ONLY,
    ROUTES,
    _call,
    _fill,
    _ids,
    _learning,
    _send,
    _shared,
)

from zerolag.accounts.models import User
from zerolag.assistant.models import AssistantJob, AssistantThread
from zerolag.autonomy import pools
from zerolag.builder.models import Project
from zerolag.connections.models import Connection
from zerolag.feedback import store as feedback_store
from zerolag.feedback.models import FeedbackItem
from zerolag.ids import new_id
from zerolag.improve import run as improve_run
from zerolag.orgs import service, shares
from zerolag.sharing.access import agent_access
from zerolag_knowledge.models import KnowledgeBase

NOT_FOUND = {"detail": "Not found"}


@pytest.fixture
def _key(app):
    """Saved cases and feedback are sealed, so these tests' app has a key."""
    from cryptography.fernet import Fernet
    from pydantic import SecretStr

    app.state.settings = app.state.settings.model_copy(
        update={"zerolag_secret_key": SecretStr(Fernet.generate_key().decode())}
    )


async def _colleague(app, owner):
    """A new account that joins the owner's organisation: (client, user id)."""
    email = f"{uuid4().hex}@example.com"
    person, pid = await _login(app, email)
    r = await owner.post("/api/organisation/invites", json={"email": email, "role": "member"})
    assert r.status_code == 201, r.text
    r = await person.post(f"/api/organisation/invites/{r.json()['id']}/accept", json={})
    assert r.status_code == 200, r.text
    return person, pid


async def _share(app, pid: str, person_id: str, level: str = "edit") -> None:
    """A co-editor share to the person, or (`use`) a use share to the owner's organisation."""
    async with app.state.sessionmaker() as s:
        project = await s.get(Project, pid)
        owner = await s.get(User, project.owner_id)
        if level == "edit":
            await shares.share(s, owner, "agent", pid, "person", person_id, "edit")
        else:
            org_id = (await service.membership(s, owner.id)).org_id
            await shares.share(s, owner, "agent", pid, "organisation", org_id, "use")
        await s.commit()


async def _coedit(app, owner, pid):
    """A colleague made a co-editor (a person edit share, no collaborator row): as migration
    0069 leaves an in-org collaborator."""
    editor, eid = await _colleague(app, owner)
    await _share(app, pid, eid)
    return editor, eid


async def _use(app, owner, pid):
    """A colleague the agent is shared with for use only (an organisation share)."""
    person, uid = await _colleague(app, owner)
    await _share(app, pid, uid, "use")
    return person, uid


# --- what a co-editor works on ---------------------------------------------------------------

# The owner's account usage and the agent's real runs aren't a co-editor's.
_HIDDEN = {"/usage", "/runs", "/runs/run_1", "/tasks", "/tasks/t1"}
EDITOR_ROUTES = [r for r in ROUTES if r[1] not in _HIDDEN]
HIDDEN_ROUTES = [r for r in ROUTES if r[1] in _HIDDEN]


@pytest.mark.parametrize(
    ("method", "path", "body"), EDITOR_ROUTES, ids=[f"{m} {p or '/'}" for m, p, _ in EDITOR_ROUTES]
)
async def test_editor_passes_agent_routes_use_share_does_not(
    app, kdb, upstream_mock, method, path, body
):
    Script(upstream_mock)
    owner, _oid, editor, _eid, pid = await _shared(app, _coedit)
    url = f"/api/projects/{pid}{path}"
    as_editor = await _call(editor, method, url, body)
    as_owner = await _call(owner, method, url, body)
    assert as_owner.status_code != 404 or as_owner.json().get("detail") != "Not found"
    assert as_editor.status_code == as_owner.status_code, (as_editor.text, as_owner.text)
    if as_editor.status_code >= 400:
        assert as_editor.json() == as_owner.json()
    # someone it is shared with for use only finds nothing on the agent's routes
    _o, _i, user, _uid, other = await _shared(app, _use)
    r = await _call(user, method, f"/api/projects/{other}{path}", body)
    assert (r.status_code, r.json()) == (404, NOT_FOUND)


@pytest.mark.parametrize(("method", "path", "body"), ALLOWED, ids=_ids(ALLOWED))
async def test_editor_works_on_the_agents_learning(
    app, kdb, upstream_mock, _key, method, path, body
):
    mine, theirs = await _learning(app), await _learning(app, _coedit)
    as_editor = await _send(theirs["helper"], method, _fill(path, theirs), body)
    as_owner = await _send(mine["owner"], method, _fill(path, mine), body)
    await asyncio.wait_for(improve_run.wait_idle(), 30)
    assert as_editor.status_code == as_owner.status_code, (as_editor.text, as_owner.text)
    if as_editor.status_code >= 400:
        detail = as_editor.json()["detail"]
        # feedback the co-editor didn't rate is only its comment: no conversation to add
        if path.endswith("/accept"):
            assert detail == "This feedback has no conversation to test with."
        else:
            assert as_editor.json() == as_owner.json()


async def test_migrated_coeditor_passes_agent_access(app, kdb):
    """An in-org collaborator after migration 0069 (an edit share, no collaborator row) is an
    editor on the agent's routes, with the owner's scope for its data."""
    owner, oid = await _login(app)
    pid, _bid = await _ready_project(app, oid, status="conversing")
    editor, eid = await _coedit(app, owner, pid)
    async with app.state.sessionmaker() as s:
        access = await agent_access(pid, s, await s.get(User, eid))
    assert (access.role, access.scope.owner_id, access.person.id) == ("editor", oid, eid)
    r = await editor.get(f"/api/projects/{pid}")
    assert r.status_code == 200, r.text
    owner_email = (await owner.get("/api/auth/me")).json()["email"]
    assert r.json()["access"] == {"role": "editor", "ownerEmail": owner_email}
    shared = (await editor.get("/api/projects/shared")).json()
    assert [(x["id"], x["access"]) for x in shared] == [(pid, "edit")]


# --- what a co-editor never reaches ------------------------------------------------------------

SHARES = [
    ("GET", "/api/agents/{pid}/shares", None),
    ("PUT", "/api/agents/{pid}/shares", {"audience": "only_me"}),
    ("GET", "/api/agents/{pid}/coeditors", None),
    ("POST", "/api/agents/{pid}/coeditors", {"email": "x@example.com"}),
    ("GET", "/api/projects/{pid}/sharing", None),
]
# Approving an improvement puts a change live: a co-editor's to do (below).
_EDITOR_MAY = {("POST", "/api/projects/{pid}/improvements/{iid}/approve")}
EDITOR_404 = (
    [r for r in OWNER_ONLY if (r[0], r[1]) not in _EDITOR_MAY]
    + SHARES
    + [(m, f"/api/projects/{{pid}}{p}", b) for m, p, b in HIDDEN_ROUTES]
)


@pytest.mark.parametrize(("method", "path", "body"), EDITOR_404, ids=_ids(EDITOR_404))
async def test_editor_404_on_owner_only_routes(app, kdb, upstream_mock, _key, method, path, body):
    seed = await _learning(app, _coedit)
    url = _fill(path, seed)
    r = await _send(seed["helper"], method, url, body)
    assert (r.status_code, r.json()) == (404, NOT_FOUND), r.text
    as_owner = await _send(seed["owner"], method, url, body)
    assert as_owner.status_code != 404 or as_owner.json()["detail"] != "Not found", as_owner.text
    await asyncio.wait_for(pools.wait_idle(), 30)  # the owner's prepare ends here


@pytest.mark.parametrize(("method", "path", "body"), OUTSIDE, ids=_ids(OUTSIDE))
async def test_editor_404_on_outside_and_can_ask(app, kdb, _key, method, path, body):
    """An AI employee's outside access (REST/MCP/A2A, keys, webhooks) and its Can ask list
    stay the owner's."""
    from test_route_sweep import _create_outside

    from zerolag.employees.models import Employee
    from zerolag.outside.models import EmployeeKey

    owner, _oid = await _login(app)
    pid, verify = await _create_outside(owner)
    editor, _eid = await _coedit(app, owner, pid)
    url = path.format(pid=pid)
    if url.endswith("/key_x"):
        async with app.state.sessionmaker() as s:
            emp = await s.scalar(select(Employee.id).where(Employee.project_id == pid))
            key = await s.scalar(select(EmployeeKey.id).where(EmployeeKey.employee_id == emp))
        url = url.replace("key_x", key)
    r = await _send(editor, method, url, body)
    assert r.status_code == 404, r.text
    await verify(owner)


async def test_editor_cannot_read_owner_usage_or_activity(app, kdb, upstream_mock):
    Script(upstream_mock, _msg([tool("ask_question", QUESTION)]))
    owner, _oid, editor, _eid, pid = await _shared(app, _coedit)
    r = await editor.post(f"/api/projects/{pid}/messages", json={"text": "x"})
    assert r.status_code == 200, r.text
    assert (await owner.get(f"/api/projects/{pid}/usage")).status_code == 200
    for path in ("/usage", "/runs", "/runs/run_1", "/tasks", "/tasks/t1"):
        r = await editor.get(f"/api/projects/{pid}{path}")
        assert (r.status_code, r.json()) == (404, NOT_FOUND), path


@pytest.mark.parametrize("join", [_coedit, _join], ids=["editor", "collaborator"])
async def test_editor_transcript_hides_owner_lists(app, kdb, upstream_mock, join):
    """Lists the builder made on the owner's turn are never sent to the model on a
    co-editor's (or collaborator's) turn, and the owner's unused names read "[not shared]",
    both to the model and in the chat they read; the stored transcript keeps them."""
    script = Script(
        upstream_mock,
        _msg([tool("list_knowledge", {}), tool("list_connections", {})]),
        _msg([{"type": "text", "text": "You have Secret ledger and hubspot."}], "end_turn"),
        _msg([{"type": "text", "text": "Done."}], "end_turn"),
    )
    owner, oid, editor, eid, pid = await _shared(app, join)
    async with app.state.sessionmaker() as s:
        s.add(KnowledgeBase(id=new_id("kb"), account_id=oid, name="Secret ledger", level="company"))
        s.add(Connection(owner_id=oid, provider="composio", app="hubspot", status="active"))
        await s.commit()
    r = await owner.post(f"/api/projects/{pid}/messages", json={"text": "What do I have?"})
    assert r.status_code == 200, r.text
    assert "Secret ledger" in json.dumps(script.bodies[1])
    r = await editor.post(f"/api/projects/{pid}/messages", json={"text": "And now?"})
    assert r.status_code == 200, r.text
    seen = json.dumps(script.bodies[2:])
    assert "Secret ledger" not in seen and "hubspot" not in seen
    assert "Listed earlier for the owner." in seen and "[not shared]" in seen
    async with app.state.sessionmaker() as s:
        project = await s.get(Project, pid)
        stored = json.dumps(project.transcript)
        mine = [m for m in project.messages if m.get("role") == "user"][-1]
    assert "Secret ledger" in stored
    me = (await editor.get("/api/auth/me")).json()
    assert mine.get("author") == me["email"] and me["id"] == eid
    # the chat they read names none of the owner's other things; the owner's names them
    read = json.dumps((await editor.get(f"/api/projects/{pid}")).json()["messages"])
    assert "Secret ledger" not in read and "hubspot" not in read
    assert "You have [not shared] and [not shared]." in read
    theirs = json.dumps((await owner.get(f"/api/projects/{pid}")).json()["messages"])
    assert "You have Secret ledger and hubspot." in theirs


# --- feedback ----------------------------------------------------------------------------------

PRIVATE = {"correction": "Say sorry", "input": "my card 4242", "output": "o", "history": []}


async def test_editor_sees_redacted_feedback_except_own_ratings(
    app, kdb, upstream_mock, _key, monkeypatch
):
    from zerolag.feedback import routes as feedback_routes

    seed = await _learning(app, _coedit)
    owner, editor, pid, oid = seed["owner"], seed["helper"], seed["pid"], seed["oid"]
    settings = app.state.settings
    async with app.state.sessionmaker() as s:
        theirs = FeedbackItem(
            project_id=pid,
            owner_id=oid,
            source="owner",
            origin="test",
            run_id="r_owner",
            rating="down",
            content_ciphertext=feedback_store.seal_content({**PRIVATE, "userId": None}, settings),
            draft_ciphertext=feedback_store.seal_content({"input": "my card 4242"}, settings),
            label="fix",
            label_reason="The card number was read back",
            case_id=seed["case"],
        )
        # someone using it as themselves rated their own run: a "user" item
        used = FeedbackItem(
            project_id=pid,
            owner_id=oid,
            source="user",
            rater_id=seed["oid"],
            origin="test",
            run_id="r_user",
            rating="down",
            content_ciphertext=feedback_store.seal_content(
                {"correction": "c", "step": None}, settings
            ),
        )
        s.add_all([theirs, used])
        await s.commit()
        theirs_id, used_id = theirs.id, used.id

    # The co-editor rates a test run of their own: kept as an "editor" item, theirs.
    async def read_run(app, project_id, run_id, origin, person_id):
        assert person_id != oid  # their own test session, never the owner's
        return {"input": "where is my parcel", "output": "here"}, []

    monkeypatch.setattr(feedback_routes.activity, "read_run", read_run)
    r = await editor.post(
        f"/api/projects/{pid}/feedback",
        json={"runId": "r_editor", "rating": "down", "correction": "Be brief", "from": "test"},
    )
    assert r.status_code == 201, r.text
    assert r.json()["input"] == "where is my parcel" and r.json()["source"] == "editor"
    async with app.state.sessionmaker() as s:
        mine = await s.scalar(select(FeedbackItem).where(FeedbackItem.run_id == "r_editor"))
    assert (mine.source, mine.rater_id) == ("editor", seed["hid"])
    # the owner's real runs (Activity) aren't the co-editor's to rate
    r = await editor.post(
        f"/api/projects/{pid}/feedback", json={"runId": "r9", "rating": "up", "from": "activity"}
    )
    assert r.status_code == 404

    seen = {i["id"]: i for i in (await editor.get(f"/api/projects/{pid}/feedback")).json()["items"]}
    assert seen[theirs_id]["correction"] == "Say sorry"
    hidden = {
        k: seen[theirs_id][k]
        for k in ("input", "output", "history", "draft", "runId", "caseId", "labelReason")
    }
    assert hidden == {
        "input": None,
        "output": None,
        "history": [],
        "draft": None,
        "runId": None,
        "caseId": None,
        "labelReason": None,
    }
    assert seen[used_id]["note"] == (
        "From someone using this shared AI employee. Their messages and app data stay private."
    )
    assert "4242" not in json.dumps(seen)
    assert seen[mine.id]["input"] == "where is my parcel"  # their own rating, whole
    full = {i["id"]: i for i in (await owner.get(f"/api/projects/{pid}/feedback")).json()["items"]}
    assert full[theirs_id]["input"] == "my card 4242"
    assert full[theirs_id]["caseId"] == seed["case"]
    assert full[used_id]["note"].startswith("From someone using your shared AI employee.")
    assert full[mine.id]["input"] == "where is my parcel"
    # an action on the item answers in the same form, and its hidden draft can't be added
    r = await editor.post(f"/api/projects/{pid}/feedback/{theirs_id}/label", json={"label": "fix"})
    assert r.status_code == 200 and "4242" not in r.text
    r = await editor.post(f"/api/projects/{pid}/feedback/{theirs_id}/accept", json={})
    assert (r.status_code, r.json()["detail"]) == (
        409,
        "This feedback has no conversation to test with.",
    )


# --- outside collaborators keep what they had -----------------------------------------------


async def test_outside_collaborator_unchanged(app, kdb, upstream_mock):
    Script(upstream_mock, _msg([tool("ask_question", QUESTION)]))
    _owner, _oid, helper, hid, pid = await _shared(app, _join)
    async with app.state.sessionmaker() as s:
        access = await agent_access(pid, s, await s.get(User, hid))
    assert access.role == "collaborator"
    r = await helper.post(f"/api/projects/{pid}/messages", json={"text": "x"})
    assert r.status_code == 200, r.text
    seen = await helper.get(f"/api/projects/{pid}/usage")
    assert seen.status_code == 200 and seen.json()["today"]["capUsd"] is None
    assert (await helper.get(f"/api/projects/{pid}/runs")).status_code == 200
    r = await helper.post(f"/api/projects/{pid}/deploy", json={})
    assert (r.status_code, r.json()) == (403, {"detail": "Only the agent's owner can do that."})
    assert (await helper.get(f"/api/projects/{pid}")).json()["access"]["role"] == "collaborator"


# --- migrated collaborators' helper threads ---------------------------------------------------


async def test_migrated_coeditors_helper_thread_stays_the_owners(app, kdb):
    """A collaborator who became a co-editor no longer reaches their old helper thread (it
    stays in the owner's account as history), and no new helper job starts on it."""
    from test_route_sweep import _make_employee

    from zerolag.employees.models import Employee

    owner, oid = await _login(app)
    employee_id, _routine = await _make_employee(owner)
    async with app.state.sessionmaker() as s:
        pid = await s.scalar(select(Employee.project_id).where(Employee.id == employee_id))
    editor, eid = await _coedit(app, owner, pid)
    async with app.state.sessionmaker() as s:
        thread = AssistantThread(owner_id=oid, agent_id=pid, helper_user_id=eid, title="t")
        s.add(thread)
        await s.commit()
        tid = thread.id
    assert (await editor.get(f"/api/employees/{pid}/helper-thread")).status_code == 404
    assert (await editor.get(f"/api/assistant/threads/{tid}")).status_code == 404
    r = await editor.post(f"/api/assistant/threads/{tid}/messages", json={"message": "hi"})
    assert r.status_code == 404
    async with app.state.sessionmaker() as s:
        assert await s.get(AssistantThread, tid) is not None
        assert (
            await s.scalars(select(AssistantJob).where(AssistantJob.thread_id == tid))
        ).all() == []


def _names_only(connected: list[dict]) -> list[dict]:
    """A connected collection as someone acting for the owner sees it when they may not read
    it themselves: its name and level, no documents (Level 10 plan 3)."""
    return [{**k, "documents": [], "can_read": False} for k in connected]


async def test_editor_reads_only_this_agents_knowledge(app, kdb, _key):
    """The agent's own documents and attached bases, as a collaborator sees them; never the
    owner's other knowledge bases."""
    seed = await _learning(app, _coedit)
    owner, editor, pid = seed["owner"], seed["helper"], seed["pid"]
    async with app.state.sessionmaker() as s:
        s.add(
            KnowledgeBase(id=new_id("kb"), account_id=seed["oid"], name="Manuals", level="company")
        )
        await s.commit()
    r = await owner.put(
        f"/api/knowledge/agents/{pid}/connections/{seed['kb']}", json={"enabled": True}
    )
    assert r.status_code == 200, r.text
    mine = (await owner.get(f"/api/knowledge/agents/{pid}")).json()
    seen = await editor.get(f"/api/knowledge/agents/{pid}")
    assert seen.status_code == 200, seen.text
    seen = seen.json()
    assert seen["connected"] == _names_only(mine["connected"]) and seen["own"] == mine["own"]
    assert seen["available"] == [] and "Manuals" not in json.dumps(seen)


async def test_each_coeditors_changes_name_them(app, kdb, _key):
    """A co-editor's Changes line carries their email, shown to the owner and to them; the
    owner's own lines carry none."""
    seed = await _learning(app, _coedit)
    owner, first, pid = seed["owner"], seed["helper"], seed["pid"]
    second, _sid = await _coedit(app, owner, pid)
    emails = {}
    for who, text in ((first, "one"), (second, "two"), (owner, "three")):
        r = await who.post(
            f"/api/projects/{pid}/cases",
            json={"case": {**NEW_CASE, "input": text}},
        )
        assert r.status_code == 201, r.text
        emails[text] = (await who.get("/api/auth/me")).json()["email"]
    for viewer in (owner, first):
        changes = (await viewer.get(f"/api/projects/{pid}/changes")).json()["changes"]
        added = [(c["actor"], c["actorEmail"]) for c in changes if c["kind"] == "case_added"]
        assert sorted(added, key=str) == sorted(
            [("editor", emails["one"]), ("editor", emails["two"]), ("owner", None)], key=str
        )


async def test_changes_name_people_only_for_owner_and_editors(app, kdb, _key):
    """An outside collaborator is outside the organisation: the Changes lines they read name
    no one, while the owner and co-editors read the co-editor's email."""
    seed = await _learning(app, _coedit)
    owner, editor, pid = seed["owner"], seed["helper"], seed["pid"]
    helper, _hid = await _join(app, owner, pid)
    r = await editor.post(f"/api/projects/{pid}/cases", json={"case": {**NEW_CASE, "input": "x"}})
    assert r.status_code == 201, r.text
    email = (await editor.get("/api/auth/me")).json()["email"]

    async def named(viewer) -> list:
        changes = (await viewer.get(f"/api/projects/{pid}/changes")).json()["changes"]
        return [(c["actor"], c["actorEmail"]) for c in changes if c["kind"] == "case_added"]

    assert await named(owner) == [("editor", email)]
    assert await named(editor) == [("editor", email)]
    assert await named(helper) == [("editor", None)]


# --- putting changes live, and a co-editor's own runs -------------------------------------------


async def test_editor_may_approve_improvements_collaborator_may_not(app, kdb, upstream_mock, _key):
    """Approving an improvement puts a change live: a co-editor may (they get the owner's
    answer), an outside collaborator still may not."""
    seed = await _learning(app, _coedit)
    owner, editor, pid, iid = seed["owner"], seed["helper"], seed["pid"], seed["iid"]
    helper, _hid = await _join(app, owner, pid)
    url = f"/api/projects/{pid}/improvements/{iid}/approve"
    as_owner = await owner.post(url, json={})
    as_editor = await editor.post(url, json={})
    assert as_owner.status_code == 409, as_owner.text  # the seeded one isn't in review
    assert (as_editor.status_code, as_editor.json()) == (409, as_owner.json())
    r = await helper.post(url, json={})
    assert (r.status_code, r.json()) == (403, {"detail": "Only the agent's owner can do that."})


async def test_release_takes_a_coeditor_as_releaser(app):
    """ "editor" is a releaser (an outside collaborator never is)."""
    from zerolag.improve import release as release_mod

    with pytest.raises(ValueError):
        await release_mod.release(app, "imp_x", "collaborator", False)
    with pytest.raises(release_mod.Refused):  # an editor is a releaser: refused for the row
        await release_mod.release(app, "imp_missing", "editor", False, actor_id="u")


async def test_editor_release_is_recorded_as_editors(app, kdb, monkeypatch, _key):
    """An improvement a co-editor approves says so: released by "editor", their Changes line
    names them, and Level 8 never counts it as the agent's own release."""
    from test_improve_api import _reviewed, _url

    from zerolag.improve.models import Improvement
    from zerolag.versions.models import AgentChange

    c, _oid, pid, _v2, iid, _ids, _fr = await _reviewed(app, monkeypatch)
    editor, eid = await _coedit(app, c, pid)
    r = await editor.post(_url(pid, f"/{iid}/approve"), json={})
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
    assert (line.actor, line.actor_id) == ("editor", eid)


async def test_owner_sees_redacted_form_of_editors_own_employee_run(app, kdb, _key, monkeypatch):
    """A co-editor rates their own AI employee run: they read it whole; the owner (and the
    learning) only its comment and the step; it can't become a test."""
    from test_employees import _employee

    from zerolag.feedback import routes as feedback_routes

    owner, oid = await _login(app)
    pid = (await _employee(app, oid)).project_id
    editor, eid = await _coedit(app, owner, pid)
    step = {"tool": "app_run", "app": "gmail", "action": "send", "status": "failed", "error": "x"}
    asked: list[str] = []

    async def read_job(app_, project_id, person_id, job_id):
        asked.append(person_id)
        return {
            "input": "Reply to Rahul about my salary",
            "history": [],
            "output": "Sent",
            "routine": None,
            "recorded": [],
        }

    async def failing_step(app_, project_id, person_id, job_id):
        asked.append(person_id)
        return {"step": step}

    monkeypatch.setattr(feedback_routes.employee_feedback, "read_job", read_job)
    monkeypatch.setattr(feedback_routes.employee_feedback, "failing_step", failing_step)
    r = await editor.post(
        f"/api/projects/{pid}/feedback",
        json={"runId": "job_1", "rating": "down", "correction": "Never send", "from": "chat"},
    )
    assert r.status_code == 201, r.text
    assert asked == [eid, eid]  # only their own job is read
    assert r.json()["input"] == "Reply to Rahul about my salary"
    fid = r.json()["id"]
    mine = {i["id"]: i for i in (await editor.get(f"/api/projects/{pid}/feedback")).json()["items"]}
    assert mine[fid]["input"] == "Reply to Rahul about my salary"
    theirs = (await owner.get(f"/api/projects/{pid}/feedback")).json()["items"]
    seen = {i["id"]: i for i in theirs}[fid]
    assert (seen["correction"], seen["step"]) == ("Never send", step)
    assert seen["input"] is None and seen["output"] is None and seen["runId"] is None
    assert "salary" not in json.dumps(theirs)
    # the stored content (what learning reads) is only the comment and the step
    async with app.state.sessionmaker() as s:
        item = await s.get(FeedbackItem, fid)
        content = feedback_store.content_of(item, app.state.settings)
    assert content == {"correction": "Never send", "step": step, "userId": None}
    for who in (owner, editor):
        r = await who.post(f"/api/projects/{pid}/feedback/{fid}/accept", json={})
        assert (r.status_code, r.json()["detail"]) == (
            409,
            "This feedback has no conversation to test with.",
        )


async def test_editor_sees_can_approve_collaborator_does_not(app, kdb, monkeypatch, _key):
    """The server lets a co-editor approve, so their view says they can; an outside
    collaborator's view still says no."""
    from test_improve_api import _reviewed, _url

    c, _oid, pid, _v2, iid, _ids, _fr = await _reviewed(app, monkeypatch)
    editor, _eid = await _coedit(app, c, pid)
    helper, _hid = await _join(app, c, pid)
    assert (await c.get(_url(pid, f"/{iid}"))).json()["canApprove"] is True
    assert (await editor.get(_url(pid, f"/{iid}"))).json()["canApprove"] is True
    latest = (await editor.get(_url(pid, "/latest"))).json()["improvement"]
    assert latest["canApprove"] is True
    assert (await helper.get(_url(pid, f"/{iid}"))).json()["canApprove"] is False


async def test_collaborator_made_coeditor_then_removed_has_no_access(app, kdb, _key):
    """An outside collaborator who joins the organisation and is made a co-editor loses their
    collaborator row then (and their helper jobs stop, as migration 0069 did), so removing the
    co-editor leaves them nothing, not helper mode."""
    from decimal import Decimal

    from test_route_sweep import _make_employee

    from zerolag.assistant import runtime as jobs
    from zerolag.employees.models import Employee
    from zerolag.sharing.models import ProjectCollaborator

    owner, oid = await _login(app)
    employee_id, _routine = await _make_employee(owner)
    async with app.state.sessionmaker() as s:
        pid = await s.scalar(select(Employee.project_id).where(Employee.id == employee_id))
    helper, hid = await _join(app, owner, pid)
    async with app.state.sessionmaker() as s:
        thread = AssistantThread(owner_id=oid, agent_id=pid, helper_user_id=hid, title="t")
        s.add(thread)
        await s.flush()
        job = AssistantJob(
            thread_id=thread.id,
            owner_id=oid,
            agent_id=pid,
            kind="employee",
            model="m",
            status="running",
            max_steps=10,
            max_usd=Decimal(1),
            max_seconds=600,
            input_json=jobs.seal([{"role": "user", "content": "hi"}], app.state.settings),
        )
        s.add(job)
        await s.commit()
        job_id = job.id
    email = (await helper.get("/api/auth/me")).json()["email"]
    r = await owner.post("/api/organisation/invites", json={"email": email, "role": "member"})
    assert r.status_code == 201, r.text
    r = await helper.post(f"/api/organisation/invites/{r.json()['id']}/accept", json={})
    assert r.status_code == 200, r.text
    r = await owner.post(f"/api/agents/{pid}/coeditors", json={"email": email})
    assert r.status_code == 201, r.text
    share_id = r.json()["coeditors"][0]["share_id"]
    assert r.json()["outside"] == []
    async with app.state.sessionmaker() as s:
        assert await s.get(ProjectCollaborator, (pid, hid)) is None
        assert (await s.get(AssistantJob, job_id)).stop_requested is True
    assert (await helper.get(f"/api/projects/{pid}")).json()["access"]["role"] == "editor"
    r = await owner.delete(f"/api/agents/{pid}/coeditors/{share_id}")
    assert r.status_code == 204, r.text
    r = await helper.get(f"/api/projects/{pid}")
    assert (r.status_code, r.json()) == (404, NOT_FOUND)


async def test_editors_token_rating_is_theirs(app, kdb, _key, monkeypatch):
    """A rating a co-editor's personal token gives is recorded as the token's, yet keyed to
    the co-editor: their own run stays readable whole by them, and a second rating replaces
    theirs, never the owner's."""
    from dataclasses import replace
    from types import SimpleNamespace

    from test_employees import _employee

    from zerolag.feedback import routes as feedback_routes

    owner, oid = await _login(app)
    pid = (await _employee(app, oid)).project_id
    editor, eid = await _coedit(app, owner, pid)
    step = {"tool": "app_run", "app": "gmail", "action": "send", "status": "failed", "error": "x"}

    async def read_job(app_, project_id, person_id, job_id):
        return {"input": "My salary", "history": [], "output": "Sent", "routine": None}

    async def failing_step(app_, project_id, person_id, job_id):
        return {"step": step}

    monkeypatch.setattr(feedback_routes.employee_feedback, "read_job", read_job)
    monkeypatch.setattr(feedback_routes.employee_feedback, "failing_step", failing_step)
    body = feedback_routes.FeedbackBody.model_validate(
        {"runId": "job_1", "rating": "down", "correction": "Never send", "from": "chat"}
    )
    async with app.state.sessionmaker() as s:
        user = await s.get(User, eid)
        access = replace(await agent_access(pid, s, user), personal_token_id="pt_1")
        out = await feedback_routes.rate_run(user, None, access, body, SimpleNamespace(app=app))
    async with app.state.sessionmaker() as s:
        item = await s.get(FeedbackItem, out["id"])
    assert (item.source, item.rater_id) == ("token", eid)
    assert item.rater_ciphertext is not None
    mine = {i["id"]: i for i in (await editor.get(f"/api/projects/{pid}/feedback")).json()["items"]}
    assert mine[item.id]["input"] == "My salary"
    theirs = {
        i["id"]: i for i in (await owner.get(f"/api/projects/{pid}/feedback")).json()["items"]
    }
    assert theirs[item.id]["input"] is None
