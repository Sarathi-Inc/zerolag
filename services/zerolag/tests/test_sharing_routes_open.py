"""Collaborators can build, test and read activity on an agent shared with them; strangers
still get 404, and every cost lands on the owner."""

import json

import pytest
from sqlalchemy import select
from test_builder_employees import employee_prd
from test_builder_loop import QUESTION, Script, _msg, tool
from test_generate_build import CASES, GOOD_PROMPT, PRD, _login, done, settle, write
from test_generate_build import Upstream as BuildUpstream
from test_generate_build import _project as _plan_project
from test_prd import prd_data
from test_runtime_preview import Upstream as PreviewUpstream
from test_runtime_preview import _ready_project, _tokens, agents  # noqa: F401  (fixture)
from test_sharing_routes import _join

from zerolag.accounts.models import User
from zerolag.builder.models import PrdVersion, Project
from zerolag.builder.prd import PrdView
from zerolag.builder.tools import dispatch
from zerolag.connections.models import Connection
from zerolag.employees.models import Employee
from zerolag.generate.models import Build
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


async def _shared(app):
    owner, oid = await _login(app)
    pid, _bid = await _ready_project(app, oid, status="conversing")
    helper, hid = await _join(app, owner, pid)
    return owner, oid, helper, hid, pid


@pytest.mark.parametrize(("method", "path", "body"), ROUTES, ids=IDS)
async def test_collaborator_gets_what_the_owner_gets(app, upstream_mock, method, path, body):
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


async def test_builder_turn_cost_lands_on_owner(app, upstream_mock):
    Script(upstream_mock, _msg([tool("ask_question", QUESTION)]))
    _owner, oid, helper, _hid, pid = await _shared(app)
    r = await helper.post(f"/api/projects/{pid}/messages", json={"text": "An FAQ bot"})
    assert r.status_code == 200, r.text
    async with app.state.sessionmaker() as s:
        events = (await s.scalars(select(UsageEvent))).all()
    assert events and all(ev.owner_id == oid for ev in events)


async def test_collaborator_sees_only_this_agents_usage(app, upstream_mock):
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
    owner, oid = await _login(app)
    pid, _bid = await _ready_project(app, oid)
    helper, _hid = await _join(app, owner, pid)
    r = await helper.post(f"/api/projects/{pid}/preview", json={})
    assert r.status_code == 200, r.text
    container = fake_target.containers[f"zl-preview-{pid}"]
    assert container.labels["zerolag.owner"] == oid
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
    assert (r.status_code, r.json()) == (403, {"detail": "AI employees can't be shared yet."})
    async with app.state.sessionmaker() as s:
        assert (await s.scalar(select(Employee).where(Employee.project_id == pid))) is None
        assert (await s.get(Project, pid)).status == "prd"
        latest = await s.scalar(
            select(PrdVersion)
            .where(PrdVersion.project_id == pid)
            .order_by(PrdVersion.version.desc())
        )
        assert latest.approved_at is None


async def test_collaborator_loses_an_agent_that_became_an_employee(app):
    owner, oid, helper, _hid, pid = await _shared(app)
    assert (await helper.get(f"/api/projects/{pid}")).status_code == 200
    async with app.state.sessionmaker() as s:
        s.add(Employee(project_id=pid, owner_id=oid, prd_version=1))
        await s.commit()
    r = await helper.get(f"/api/projects/{pid}")
    assert (r.status_code, r.json()) == (404, {"detail": "Not found"})
    assert (await owner.get(f"/api/projects/{pid}")).status_code == 200


async def test_collaborator_approve_builds_on_the_owners_account(app, upstream_mock):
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
    assert out.is_error and out.result == "AI employees can't be shared yet."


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
