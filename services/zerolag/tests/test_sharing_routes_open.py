"""Collaborators can build, test and read activity on an agent shared with them; strangers
still get 404, and every cost lands on the owner."""

import asyncio
import json

import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import select
from test_builder_employees import employee_prd
from test_builder_loop import QUESTION, Script, _msg, tool
from test_generate_build import CASES, GOOD_PROMPT, PRD, _login, done, settle, write
from test_generate_build import Upstream as BuildUpstream
from test_generate_build import _project as _plan_project
from test_prd import prd_data
from test_runtime_preview import Upstream as PreviewUpstream
from test_runtime_preview import (  # noqa: F401  (fixtures)
    _close_native,
    _ready_project,
    _tokens,
    agents,
)
from test_sharing_routes import _join

from zerolag.accounts.models import User
from zerolag.builder.models import PrdVersion, Project
from zerolag.builder.prd import PrdView
from zerolag.builder.tools import dispatch
from zerolag.connections.models import Connection
from zerolag.employees.models import Employee
from zerolag.generate.models import Build
from zerolag.ids import new_id
from zerolag.improve import run as improve_run
from zerolag.proxy.metering import UsageEvent
from zerolag_knowledge.models import KnowledgeBase

# Every route opened to collaborators: (method, path under /api/projects/{pid}, json body).
# The project is "conversing" with a finished build, so each write is a deterministic 409
# (no plan, not rebuildable, not ready, no test session) and each read answers.
ROUTES = [
    # builder
    ("GET", "", None),
    ("GET", "/usage", None),
    ("GET", "/versions", None),
    ("POST", "/messages", {"text": "hello"}),
    ("POST", "/approve", {}),
    # generate
    ("GET", "/build", None),
    ("POST", "/rebuild", {}),
    ("POST", "/rebuild-template", {}),
    # preview (15)
    ("POST", "/preview", {}),
    ("GET", "/preview", None),
    ("DELETE", "/preview", None),
    ("POST", "/preview/runs", {"input": "hi"}),
    ("GET", "/preview/runs/run_1", None),
    ("POST", "/preview/conversations", {}),
    ("POST", "/preview/conversations/c1/messages", {"message": "hi"}),
    ("DELETE", "/preview/memory", None),
    ("POST", "/preview/tasks", {}),
    ("GET", "/preview/tasks", None),
    ("GET", "/preview/tasks/t1", None),
    ("GET", "/preview/tasks/t1/items", None),
    ("POST", "/preview/tasks/t1/cancel", {}),
    ("GET", "/preview/tasks/t1/events", None),
    ("POST", "/preview/restart", {}),
    # activity
    ("GET", "/runs", None),
    ("GET", "/runs/run_1", None),
    ("GET", "/tasks", None),
    ("GET", "/tasks/t1", None),
]
IDS = [f"{m} {p or '/'}" for m, p, _ in ROUTES]


async def _call(client, method: str, url: str, body):
    if body is None:
        return await client.request(method, url)
    return await client.request(method, url, json=body)


async def _shared(app, join=_join):
    """`join(app, owner, pid)` -> (client, user id) of the person it is shared with: a
    collaborator by default (`test_coeditor_access` passes a co-editor's)."""
    owner, oid = await _login(app)
    pid, _bid = await _ready_project(app, oid, status="conversing")
    helper, hid = await join(app, owner, pid)
    return owner, oid, helper, hid, pid


@pytest.mark.parametrize(("method", "path", "body"), ROUTES, ids=IDS)
async def test_collaborator_gets_what_the_owner_gets(app, kdb, upstream_mock, method, path, body):
    Script(upstream_mock)  # a builder turn answers "done"
    owner, _oid, helper, _hid, pid = await _shared(app)
    url = f"/api/projects/{pid}{path}"
    as_helper = await _call(helper, method, url, body)
    as_owner = await _call(owner, method, url, body)
    assert as_owner.status_code != 404 or as_owner.json().get("detail") != "Not found"
    assert as_helper.status_code == as_owner.status_code, (as_helper.text, as_owner.text)
    if as_helper.status_code >= 400:
        assert as_helper.json() == as_owner.json()


@pytest.mark.parametrize(("method", "path", "body"), ROUTES, ids=IDS)
async def test_stranger_still_404(app, upstream_mock, method, path, body):
    Script(upstream_mock)
    _owner, _oid, _helper, _hid, pid = await _shared(app)
    stranger, _ = await _login(app)
    r = await _call(stranger, method, f"/api/projects/{pid}{path}", body)
    assert (r.status_code, r.json()) == (404, {"detail": "Not found"})


async def test_builder_turn_cost_lands_on_owner(app, kdb, upstream_mock):
    Script(upstream_mock, _msg([tool("ask_question", QUESTION)]))
    _owner, oid, helper, _hid, pid = await _shared(app)
    r = await helper.post(f"/api/projects/{pid}/messages", json={"text": "An FAQ bot"})
    assert r.status_code == 200, r.text
    async with app.state.sessionmaker() as s:
        events = (await s.scalars(select(UsageEvent))).all()
    assert events and all(ev.owner_id == oid for ev in events)


async def test_collaborator_sees_only_this_agents_usage(app, kdb, upstream_mock):
    Script(upstream_mock, _msg([tool("ask_question", QUESTION)]))
    owner, _oid, helper, _hid, pid = await _shared(app)
    r = await helper.post(f"/api/projects/{pid}/messages", json={"text": "x"})
    assert r.status_code == 200, r.text
    mine = (await owner.get(f"/api/projects/{pid}/usage")).json()
    seen = (await helper.get(f"/api/projects/{pid}/usage")).json()
    for key in ("accountSpentUsd", "capUsd", "agentSpentUsd", "agentCapUsd"):
        assert mine["today"][key] is not None, key
        assert seen["today"][key] is None, key
    # this agent's own figures are the same for both
    assert seen["today"]["spentUsd"] == mine["today"]["spentUsd"]
    assert seen["daily"] == mine["daily"]
    assert {k: v for k, v in seen.items() if k != "today"} == {
        k: v for k, v in mine.items() if k != "today"
    }


async def test_collaborator_test_session_runs_as_the_owner(
    app,
    upstream_mock,
    fake_target,
    agents,  # noqa: F811
):
    PreviewUpstream(upstream_mock)
    key = SecretStr(Fernet.generate_key().decode())  # chat agents need Zerolag's secret key
    app.state.settings = app.state.settings.model_copy(update={"zerolag_secret_key": key})
    owner, oid = await _login(app)
    pid, _bid = await _ready_project(app, oid)
    helper, _hid = await _join(app, owner, pid)
    r = await helper.post(f"/api/projects/{pid}/preview", json={})
    assert r.status_code == 200, r.text
    assert fake_target.containers == {}  # a chat agent's session runs inside Zerolag
    session = app.state.previews[(pid, oid)]  # the owner's own session
    assert session.owner_id == oid and session.person_id == oid  # run as the owner
    [token] = await _tokens(app, oid)
    assert token.owner_id == oid
    r = await helper.post(f"/api/projects/{pid}/preview/runs", json={"input": "refund"})
    assert r.status_code == 200 and r.json()["status"] == "succeeded", r.text
    assert (await owner.get(f"/api/projects/{pid}/preview")).json()["status"] == "running"
    assert (await helper.delete(f"/api/projects/{pid}/preview")).status_code == 200


# --- AI employees stay the owner's ------------------------------------------------------------


async def _plan(app, pid: str, data: dict, owner_id: str) -> None:
    """Store `data` as the project's next plan version and put the project in "prd"."""
    async with app.state.sessionmaker() as s:
        n = len((await s.scalars(select(PrdVersion).where(PrdVersion.project_id == pid))).all())
        s.add(PrdVersion(project_id=pid, owner_id=owner_id, version=n + 1, data=data))
        (await s.get(Project, pid)).status = "prd"
        await s.commit()


async def test_collaborator_cannot_approve_an_employee_plan(app):
    _owner, oid, helper, _hid, pid = await _shared(app)
    await _plan(app, pid, employee_prd(), oid)
    r = await helper.post(f"/api/projects/{pid}/approve", json={})
    assert (r.status_code, r.json()) == (
        403,
        {"detail": "Only the agent's owner can turn it into an AI employee."},
    )
    async with app.state.sessionmaker() as s:
        assert (await s.scalar(select(Employee).where(Employee.project_id == pid))) is None
        assert (await s.get(Project, pid)).status == "prd"
        latest = await s.scalar(
            select(PrdVersion)
            .where(PrdVersion.project_id == pid)
            .order_by(PrdVersion.version.desc())
        )
        assert latest.approved_at is None


async def test_collaborator_keeps_an_agent_that_became_an_employee(app, kdb):
    """Helper mode: an agent the owner turns into an AI employee stays shared."""
    owner, oid, helper, _hid, pid = await _shared(app)
    async with app.state.sessionmaker() as s:
        s.add(Employee(project_id=pid, owner_id=oid, prd_version=1))
        await s.commit()
    assert (await helper.get(f"/api/projects/{pid}")).status_code == 200
    assert (await owner.get(f"/api/projects/{pid}")).status_code == 200


async def test_collaborator_approve_builds_on_the_owners_account(app, kdb, upstream_mock):
    up = BuildUpstream(
        upstream_mock,
        _msg([write("prompt.md", GOOD_PROMPT), write("tests/cases.yaml", CASES)]),
        _msg([done()]),
    )
    owner, oid = await _login(app)
    pid = await _plan_project(app, oid)
    helper, hid = await _join(app, owner, pid)
    r = await helper.post(f"/api/projects/{pid}/approve", json={})
    assert r.status_code == 200, r.text
    await settle()
    assert up.builder_bodies  # the build ran
    async with app.state.sessionmaker() as s:
        version = await s.scalar(select(PrdVersion).where(PrdVersion.project_id == pid))
        build = await s.scalar(select(Build).where(Build.project_id == pid))
        events = (await s.scalars(select(UsageEvent))).all()
    assert version.approved_at is not None and version.owner_id == oid
    assert build.owner_id == oid
    assert events and {e.owner_id for e in events} == {oid}
    assert hid != oid


# --- the builder keeps the owner's other knowledge and apps from a collaborator -------------


async def _tooled(kdb, plan: dict) -> None:
    """u1 owns agent a1 (latest plan `plan`), company bases "HR policies" and "Manuals", and
    connected gmail and slack."""
    async with kdb() as db:
        db.add(User(id="u1", email="a@x.io", password_hash="x"))
        await db.flush()
        db.add(Project(id="a1", owner_id="u1", title="HR bot", prompt="p", status="prd"))
        await db.flush()
        view = PrdView.model_validate({**plan, "modelTier": PRD["modelTier"], "version": 1})
        stored = view.model_dump(by_alias=True, mode="json")
        db.add(PrdVersion(project_id="a1", owner_id="u1", version=1, data=stored))
        db.add_all(
            [
                KnowledgeBase(id="hr", account_id="u1", name="HR policies", level="company"),
                KnowledgeBase(id="man", account_id="u1", name="Manuals", level="company"),
                Connection(owner_id="u1", provider="composio", app="gmail", status="active"),
                Connection(owner_id="u1", provider="composio", app="slack", status="active"),
            ]
        )
        await db.commit()


async def _tool(kdb, name: str, data, *, collaborator: bool, app=None):
    async with kdb() as db:
        project = await db.get(Project, "a1")
        out = await dispatch(name, data, db=db, project=project, app=app, collaborator=collaborator)
        await db.rollback()
        return out


KNOWS_HR = prd_data(
    knowledge={
        "purpose": "Answers from HR documents.",
        "ownDocuments": True,
        "companyKnowledge": ["hr policies"],
    }
)


async def test_collaborator_lists_only_the_plans_knowledge(kdb):
    await _tooled(kdb, KNOWS_HR)
    owner = json.loads((await _tool(kdb, "list_knowledge", {}, collaborator=False)).result)
    assert [b["name"] for b in owner["company_knowledge"]] == ["HR policies", "Manuals"]
    helper = await _tool(kdb, "list_knowledge", {}, collaborator=True)
    assert [b["name"] for b in json.loads(helper.result)["company_knowledge"]] == ["HR policies"]
    assert "Manuals" not in helper.result


async def test_collaborator_lists_only_the_plans_apps(kdb):
    await _tooled(kdb, KNOWS_HR)
    owner = json.loads((await _tool(kdb, "list_connections", {}, collaborator=False)).result)
    assert [c["app"] for c in owner["connections"]] == ["gmail", "slack"]
    helper = json.loads((await _tool(kdb, "list_connections", {}, collaborator=True)).result)
    assert helper["connections"] == []


@pytest.mark.parametrize(
    "plan",
    [
        prd_data(
            knowledge={
                "purpose": "Answers from HR documents.",
                "ownDocuments": True,
                "companyKnowledge": ["HR policies", "Manuals"],
            }
        ),
        prd_data(
            knowledge={
                "purpose": "Answers from HR documents.",
                "ownDocuments": False,
                "companyKnowledge": ["Manuals"],
            }
        ),
        prd_data(tools=["apps_list", "app_run"]),
    ],
    ids=["adds-a-base", "swaps-a-base", "adds-app-tools"],
)
async def test_collaborator_cannot_add_the_owners_knowledge_or_apps(kdb, plan):
    await _tooled(kdb, KNOWS_HR)
    out = await _tool(kdb, "submit_prd", plan, collaborator=True)
    assert out.is_error and out.result == "Only the agent's owner can add knowledge or apps."
    async with kdb() as db:
        assert len((await db.scalars(select(PrdVersion))).all()) == 1


async def test_collaborator_cannot_submit_an_employee_plan(kdb):
    await _tooled(kdb, KNOWS_HR)
    out = await _tool(kdb, "submit_prd", employee_prd(), collaborator=True)
    assert out.is_error and out.result == "Only the agent's owner can turn it into an AI employee."


async def test_collaborator_can_keep_the_plans_knowledge(kdb, app):
    await _tooled(kdb, KNOWS_HR)
    same = prd_data(
        job="Answers HR questions.",
        knowledge={
            "purpose": "Answers from HR documents.",
            "ownDocuments": False,
            "companyKnowledge": ["HR Policies"],
        },
    )
    out = await _tool(kdb, "submit_prd", same, collaborator=True, app=app)
    assert not out.is_error, out.result
    # the owner may add any base of theirs
    more = prd_data(
        knowledge={
            "purpose": "Answers from HR documents.",
            "ownDocuments": True,
            "companyKnowledge": ["Manuals"],
        }
    )
    assert not (await _tool(kdb, "submit_prd", more, collaborator=False, app=app)).is_error


async def test_collaborator_turn_hides_the_owners_earlier_lists(app, kdb, upstream_mock):
    """Lists the builder made on an owner's turn (all company knowledge, all connected apps)
    are not sent to the model on a collaborator's turn; the stored transcript keeps them."""
    script = Script(
        upstream_mock,
        _msg([tool("list_knowledge", {}), tool("list_connections", {})]),
        _msg([{"type": "text", "text": "Listed."}], "end_turn"),
        _msg([tool("list_knowledge", {})]),
        _msg([{"type": "text", "text": "Done."}], "end_turn"),
    )
    owner, oid, helper, _hid, pid = await _shared(app)
    async with app.state.sessionmaker() as s:
        s.add(KnowledgeBase(id=new_id("kb"), account_id=oid, name="Secret ledger", level="company"))
        s.add(Connection(owner_id=oid, provider="composio", app="hubspot", status="active"))
        await s.commit()
    r = await owner.post(f"/api/projects/{pid}/messages", json={"text": "What do I have?"})
    assert r.status_code == 200, r.text
    assert "Secret ledger" in json.dumps(script.bodies[1])  # the owner's own turn
    assert "hubspot" in json.dumps(script.bodies[1])
    r = await helper.post(f"/api/projects/{pid}/messages", json={"text": "And now?"})
    assert r.status_code == 200, r.text
    seen = json.dumps(script.bodies[2:])
    assert "Secret ledger" not in seen and "hubspot" not in seen
    assert "Listed earlier for the owner." in seen
    # the collaborator's own list in this turn reaches the model as it is
    last = script.bodies[3]["messages"][-1]["content"]
    assert [b["content"] for b in last] != ["Listed earlier for the owner."]
    async with app.state.sessionmaker() as s:
        stored = json.dumps((await s.get(Project, pid)).transcript)
    assert "Secret ledger" in stored and "hubspot" in stored


async def test_collaborator_turn_hides_unused_names_in_earlier_replies(app, kdb, upstream_mock):
    """Names of the owner's knowledge bases and apps in an earlier assistant reply, that the
    plan doesn't use, read "[not shared]" in a collaborator's copy; the stored text keeps them."""
    script = Script(
        upstream_mock,
        _msg(
            [{"type": "text", "text": "You have Secret Ledger and HubSpot, and HR Policies."}],
            "end_turn",
        ),
        _msg([{"type": "text", "text": "Done."}], "end_turn"),
    )
    owner, oid, helper, _hid, pid = await _shared(app)
    async with app.state.sessionmaker() as s:
        s.add(KnowledgeBase(id=new_id("kb"), account_id=oid, name="Secret ledger", level="company"))
        s.add(KnowledgeBase(id=new_id("kb"), account_id=oid, name="HR Policies", level="company"))
        s.add(Connection(owner_id=oid, provider="composio", app="hubspot", status="active"))
        plan = (await s.scalars(select(PrdVersion).where(PrdVersion.project_id == pid))).first()
        plan.data = {
            **plan.data,
            "knowledge": {
                "purpose": "Answers from HR documents.",
                "ownDocuments": False,
                "companyKnowledge": ["HR Policies"],
            },
        }
        await s.commit()
    r = await owner.post(f"/api/projects/{pid}/messages", json={"text": "What do I have?"})
    assert r.status_code == 200, r.text
    r = await helper.post(f"/api/projects/{pid}/messages", json={"text": "And now?"})
    assert r.status_code == 200, r.text
    seen = json.dumps(script.bodies[1]["messages"])
    assert "Secret Ledger" not in seen and "HubSpot" not in seen
    assert "[not shared] and [not shared], and HR Policies." in seen  # the plan's base stays
    async with app.state.sessionmaker() as s:
        stored = json.dumps((await s.get(Project, pid)).transcript)
    assert "Secret Ledger and HubSpot" in stored


# --- the remaining agent routes: learning, knowledge, deploy and autonomy -------------------

NEW_CASE = {
    "example": 0,
    "input": "Where is my order?",
    "checks": [{"kind": "contains", "value": "order"}],
}
EDITED_CASE = {**NEW_CASE, "input": "Where is my parcel?"}
FILES = object()  # marker: send a multipart upload

# Open to collaborators. Paths use {pid}, {case}, {fid}, {iid}, {run}, filled per project.
ALLOWED = [
    # versions and saved tests
    ("GET", "/api/projects/{pid}/changes", None),
    ("GET", "/api/projects/{pid}/cases", None),
    ("POST", "/api/projects/{pid}/cases", {"case": NEW_CASE}),
    ("PUT", "/api/projects/{pid}/cases/{case}", {"case": EDITED_CASE}),
    ("DELETE", "/api/projects/{pid}/cases/{case}", None),
    ("POST", "/api/projects/{pid}/cases/runs", {"version": 99}),
    ("GET", "/api/projects/{pid}/cases/runs/latest", None),
    ("GET", "/api/projects/{pid}/cases/runs/{run}", None),
    # feedback
    ("POST", "/api/projects/{pid}/feedback", {"runId": "r9", "rating": "up", "from": "test"}),
    ("GET", "/api/projects/{pid}/feedback", None),
    ("POST", "/api/projects/{pid}/feedback/{fid}/accept", {}),
    ("POST", "/api/projects/{pid}/feedback/{fid}/dismiss", {}),
    ("POST", "/api/projects/{pid}/feedback/{fid}/label", {"label": "preference"}),
    ("POST", "/api/projects/{pid}/feedback/{fid}/sort", {}),
    # improvements (not approve)
    ("POST", "/api/projects/{pid}/improvements", {}),
    ("GET", "/api/projects/{pid}/improvements/latest", None),
    ("GET", "/api/projects/{pid}/improvements/{iid}", None),
    ("POST", "/api/projects/{pid}/improvements/{iid}/retry", {}),
    ("POST", "/api/projects/{pid}/improvements/{iid}/discard", {}),
    # this agent's knowledge: read and search
    ("GET", "/api/knowledge/agents/{pid}", None),
    ("POST", "/api/knowledge/agents/{pid}/search", {"query": "refund"}),
]
OWNER_ONLY = [
    ("POST", "/api/projects/{pid}/changes/revert", {"version": 99}),
    ("POST", "/api/projects/{pid}/improvements/{iid}/approve", {}),
    # writes into a live agent's memory of a real caller
    ("POST", "/api/projects/{pid}/feedback/{fid}/save-preference", {}),
    # deploy
    ("POST", "/api/projects/{pid}/deploy", {}),
    ("POST", "/api/projects/{pid}/deployment/webhook-secret", {}),
    ("GET", "/api/projects/{pid}/deployment", None),
    ("POST", "/api/projects/{pid}/undeploy", {}),
    # autonomy
    ("GET", "/api/projects/{pid}/autonomy", None),
    ("PUT", "/api/projects/{pid}/autonomy", {"mode": "off"}),
    ("POST", "/api/projects/{pid}/autonomy/prepare", {}),
    # attaching, detaching and uploading knowledge
    ("PUT", "/api/knowledge/agents/{pid}/connections/{kb}", {"enabled": True}),
    ("PUT", "/api/knowledge/agents/{pid}/documents/doc_missing", {"enabled": False}),
    ("POST", "/api/knowledge/agents/{pid}/documents", FILES),
    # the agent's skills (a new plan version put live)
    ("PUT", "/api/agents/{pid}/skills", []),
    # a team lead's team build and Try again (Level 9)
    ("GET", "/api/projects/{pid}/team-build", None),
    ("POST", "/api/projects/{pid}/team-build/retry", {}),
]
# Sharing management: owner-only except a collaborator removing themselves; tested in
# test_sharing_routes.py (invite links) and test_share_routes.py (organisation shares).
SHARING = [
    ("GET", "/api/agents/{pid}/shares", None),
    ("PUT", "/api/agents/{pid}/shares", {"audience": "only_me"}),
    # co-editors: the owner's, except a co-editor leaving (tested in test_coeditors.py)
    ("GET", "/api/agents/{pid}/coeditors", None),
    ("POST", "/api/agents/{pid}/coeditors", {"email": "x@example.com"}),
    ("DELETE", "/api/agents/{pid}/coeditors/me", None),
    ("DELETE", "/api/agents/{pid}/coeditors/shr_x", None),
    ("POST", "/api/projects/{pid}/invite-links", {}),
    ("GET", "/api/projects/{pid}/sharing", None),
    ("PUT", "/api/projects/{pid}/sharing/allowance", {"helperAllowanceUsd": "1.00"}),
    ("DELETE", "/api/projects/{pid}/invite-links/lnk_x", None),
    ("DELETE", "/api/projects/{pid}/collaborators/usr_x", None),
]
# The owner, and anyone a share reaches (use or edit), make their own copy of it (plan 2c;
# tested in test_copy_agent.py): the copy is theirs, so it is not the owner's agent route.
# A collaborator (helper mode) is refused in `sharing.copy.copy_agent`: 404, nothing made.
COPY = [("POST", "/api/agents/{pid}/copy", {})]
# Never shared: the agent's app permissions key on the signed-in person (the owner's apps),
# an AI employee's outside access and its Can ask list (owner-only in helper mode).
OUTSIDE = [
    ("GET", "/api/employees/{pid}/outside", None),
    ("POST", "/api/employees/{pid}/outside/enable", {}),
    ("POST", "/api/employees/{pid}/outside/disable", {}),
    ("POST", "/api/employees/{pid}/outside/keys", {"name": "Helper's key"}),
    ("DELETE", "/api/employees/{pid}/outside/keys/key_x", None),
    ("POST", "/api/employees/{pid}/outside/webhook-secret", {}),
    # the owner's Can ask list (the agents an employee may hand work to)
    ("GET", "/api/employees/{pid}/can-ask", None),
    ("PUT", "/api/employees/{pid}/can-ask", {"member_ids": []}),
    ("GET", "/api/employees/{pid}/can-ask/options", None),
]
# Helper mode (tested in test_helper_threads.py): the collaborator's own test conversation,
# and the owner's list of them.
HELPER = [
    ("GET", "/api/employees/{pid}/helper-thread", None),
    ("POST", "/api/employees/{pid}/helper-thread/new", {}),
    ("GET", "/api/employees/{pid}/helper-threads", None),
]
# A person using a shared AI employee (Level 10): their own routine switch and their own
# ratings. A collaborator without a use share finds nothing.
PERSONAL = [
    ("PUT", "/api/employees/{pid}/routines/r_key/me", {"enabled": True}),
    ("POST", "/api/employees/{pid}/feedback", {"runId": "r9", "rating": "up", "from": "chat"}),
    ("GET", "/api/employees/{pid}/feedback", None),
]
NOT_SHARED = [
    ("GET", "/api/agents/{pid}/permissions", None),
    ("DELETE", "/api/agents/{pid}/permissions/gmail/send", None),
    ("DELETE", "/api/agents/{pid}/permissions/spr_x", None),
    ("GET", "/api/agents/{pid}/auto-limit", None),
    ("PUT", "/api/agents/{pid}/auto-limit", {"limit": 5}),
    *OUTSIDE,
    *PERSONAL,
]


def _ids(routes):
    return [f"{m} {p.split('{pid}', 1)[1] or '/'} ({p.split('/')[2]})" for m, p, _ in routes]


async def _send(client, method: str, url: str, body):
    if body is FILES:
        return await client.post(url, files=[("files", ("notes.exe", b"x", "text/plain"))])
    return await _call(client, method, url, body)


async def _learning(app, join=_join) -> dict[str, str]:
    """A shared chat agent with a saved case, a finished case run, a thumbs-up feedback item,
    a version with no build, a failed improvement and an unattached company knowledge base.
    `join` as for `_shared`."""
    from zerolag.feedback import store as feedback_store
    from zerolag.feedback.models import FeedbackItem
    from zerolag.improve.models import Improvement
    from zerolag.versions import cases as saved
    from zerolag.versions.models import AgentVersion, CaseRun, SavedCase

    settings = app.state.settings
    owner, oid, helper, hid, pid = await _shared(app, join)
    async with app.state.sessionmaker() as s:
        case = SavedCase(
            project_id=pid,
            owner_id=oid,
            source="owner",
            case_ciphertext=saved.seal_case(NEW_CASE | {"input": "Seeded"}, settings),
            case_hash=saved.case_hash(NEW_CASE | {"input": "Seeded"}),
        )
        run = CaseRun(project_id=pid, owner_id=oid, version_number=1, status="done")
        item = FeedbackItem(
            project_id=pid,
            owner_id=oid,
            source="owner",
            origin="test",
            run_id="r1",
            rating="up",
            content_ciphertext=feedback_store.seal_content(
                {"correction": None, "input": "i", "output": "o", "history": [], "userId": None},
                settings,
            ),
        )
        build_id = await s.scalar(select(Build.id).where(Build.project_id == pid))
        version = AgentVersion(
            project_id=pid, owner_id=oid, number=1, build_id=build_id, kind="plan", summary="v1"
        )
        kb = KnowledgeBase(id=new_id("kb"), account_id=oid, name="HR policies", level="company")
        s.add_all([case, run, item, version, kb])
        await s.flush()
        imp = Improvement(
            project_id=pid, owner_id=oid, status="failed", base_version_id=version.id, error="x"
        )
        s.add(imp)
        await s.commit()
        ids = {"case": case.id, "run": run.id, "fid": item.id, "iid": imp.id, "kb": kb.id}
    return {
        "owner": owner,
        "oid": oid,
        "helper": helper,
        "hid": hid,
        "pid": pid,
        **ids,
    }


@pytest.fixture
def _key(app):
    """Saved cases and feedback are sealed, so these tests' app has a key."""
    from cryptography.fernet import Fernet
    from pydantic import SecretStr

    app.state.settings = app.state.settings.model_copy(
        update={"zerolag_secret_key": SecretStr(Fernet.generate_key().decode())}
    )


def _fill(path: str, seed: dict) -> str:
    return path.format(**{k: v for k, v in seed.items() if isinstance(v, str)})


@pytest.mark.parametrize(("method", "path", "body"), ALLOWED, ids=_ids(ALLOWED))
async def test_collaborator_works_on_the_agents_learning(
    app, kdb, upstream_mock, _key, method, path, body
):
    # Two identical agents: the collaborator acts on one, the owner on the other.
    mine, theirs = await _learning(app), await _learning(app)
    as_helper = await _send(theirs["helper"], method, _fill(path, theirs), body)
    as_owner = await _send(mine["owner"], method, _fill(path, mine), body)
    await asyncio.wait_for(improve_run.wait_idle(), 30)  # a started improvement ends here
    assert as_owner.status_code not in (403, 404) or as_owner.json()["detail"] not in (
        "Not found",
        "Only the agent's owner can do that.",
    ), as_owner.text
    assert as_helper.status_code == as_owner.status_code, (as_helper.text, as_owner.text)
    if as_helper.status_code >= 400:
        assert as_helper.json() == as_owner.json()


@pytest.mark.parametrize(("method", "path", "body"), OWNER_ONLY, ids=_ids(OWNER_ONLY))
async def test_owner_only_routes_refuse_a_collaborator(
    app, kdb, upstream_mock, _key, method, path, body
):
    seed = await _learning(app)
    url = _fill(path, seed)
    r = await _send(seed["helper"], method, url, body)
    assert (r.status_code, r.json()) == (403, {"detail": "Only the agent's owner can do that."})
    as_owner = await _send(seed["owner"], method, url, body)
    assert as_owner.status_code not in (403, 404) or as_owner.json()["detail"] != "Not found", (
        as_owner.text
    )
    from zerolag.autonomy import pools

    await asyncio.wait_for(pools.wait_idle(), 30)  # the owner's prepare ends here


@pytest.mark.parametrize(
    ("method", "path", "body"), ALLOWED + OWNER_ONLY, ids=_ids(ALLOWED + OWNER_ONLY)
)
async def test_stranger_gets_404_on_the_remaining_routes(
    app, kdb, upstream_mock, _key, method, path, body
):
    seed = await _learning(app)
    stranger, _ = await _login(app)
    r = await _send(stranger, method, _fill(path, seed), body)
    assert (r.status_code, r.json()) == (404, {"detail": "Not found"})


@pytest.mark.parametrize(("method", "path", "body"), NOT_SHARED, ids=_ids(NOT_SHARED))
async def test_agent_app_permissions_stay_the_owners(app, kdb, _key, method, path, body):
    seed = await _learning(app)
    r = await _send(seed["helper"], method, _fill(path, seed), body)
    assert r.status_code == 404


@pytest.mark.parametrize(("method", "path", "body"), OUTSIDE, ids=_ids(OUTSIDE))
async def test_employee_outside_access_stays_the_owners(app, kdb, _key, method, path, body):
    """A collaborator on an employee's project (helper mode): the outside-access routes
    answer "not found" and change nothing."""
    from test_route_sweep import _create_outside

    from zerolag.employees.models import Employee
    from zerolag.outside.models import EmployeeKey
    from zerolag.sharing.models import ProjectCollaborator

    owner, oid = await _login(app)
    pid, verify = await _create_outside(owner)
    helper, hid = await _login(app)
    async with app.state.sessionmaker() as s:
        s.add(ProjectCollaborator(project_id=pid, user_id=hid, added_by=oid))
        await s.commit()
    url = path.format(pid=pid)
    if url.endswith("/key_x"):
        async with app.state.sessionmaker() as s:
            emp = await s.scalar(select(Employee.id).where(Employee.project_id == pid))
            key = await s.scalar(select(EmployeeKey.id).where(EmployeeKey.employee_id == emp))
        url = url.replace("key_x", key)
    r = await _send(helper, method, url, body)
    assert r.status_code == 404, r.text
    await verify(owner)
    assert (await owner.get(f"/api/employees/{pid}/outside")).json()["enabled"] is True


async def test_collaborators_case_is_the_owners(app, kdb, _key):
    from zerolag.versions.models import SavedCase

    seed = await _learning(app)
    r = await seed["helper"].post(f"/api/projects/{seed['pid']}/cases", json={"case": NEW_CASE})
    assert r.status_code == 201, r.text
    async with app.state.sessionmaker() as s:
        row = await s.get(SavedCase, r.json()["id"])
    assert row.owner_id == seed["oid"]


def _names_only(connected: list[dict]) -> list[dict]:
    """A connected collection as someone acting for the owner sees it when they may not read
    it themselves: its name and level, no documents (Level 10 plan 3)."""
    return [{**k, "documents": [], "can_read": False} for k in connected]


async def test_collaborator_sees_only_this_agents_knowledge(app, kdb, _key):
    seed = await _learning(app)
    owner, helper, pid = seed["owner"], seed["helper"], seed["pid"]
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
    assert [k["name"] for k in mine["connected"]] == ["HR policies"]
    assert [k["name"] for k in mine["available"]] == ["Manuals"]
    seen = await helper.get(f"/api/knowledge/agents/{pid}")
    assert seen.status_code == 200, seen.text
    seen = seen.json()
    assert seen["connected"] == _names_only(mine["connected"])
    assert seen["own"] == mine["own"]
    assert seen["available"] == []
    assert "Manuals" not in json.dumps(seen)


def _resolve(app, method: str, url: str) -> tuple[str, str] | None:
    """The app route (method, path template) a request would reach, as the router picks it."""
    from starlette.routing import Match
    from test_route_sweep import _walk

    scope = {"type": "http", "method": method, "path": url}
    for route in _walk(app.routes):
        if not hasattr(route, "matches"):
            continue
        match, _ = route.matches(scope)
        if match == Match.FULL:
            return method, route.path
    return None


async def test_every_agent_route_is_classified(app):
    from test_route_sweep import _api_routes

    agent_routes = {
        (m, p)
        for m, p in _api_routes(app)
        if "{project_id}" in p or p.startswith(("/api/agents/{agent_id}", "/api/knowledge/agents/"))
    }
    seed = {k: f"x_{k}" for k in ("pid", "case", "fid", "iid", "run", "kb")}
    classified = {_resolve(app, m, f"/api/projects/p1{p}") for m, p, _ in ROUTES}
    for listed in (ALLOWED, OWNER_ONLY, SHARING, NOT_SHARED, HELPER, COPY):
        classified |= {_resolve(app, m, _fill(p, seed)) for m, p, _ in listed}
    unclassified = sorted(agent_routes - classified)
    assert not unclassified, f"classify these for collaborators: {unclassified}"
