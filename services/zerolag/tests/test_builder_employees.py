"""The builder plans AI employees (Level 5 plan 5, Task 4): the PRD's `employee` section,
approval activates (never builds), the template switches refuse employees, the capability
list, `list_connections`, and a scripted turn that plans an employee."""

import json
from uuid import uuid4

import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy import select
from test_builder_loop import PW, SUMMARY, Script, _msg, _turn, _versions, prd_input, text, tool

from zerolag.accounts.models import User
from zerolag.assistant.prompt import SYSTEM_PROMPT
from zerolag.builder.capabilities import EMPLOYEES, capabilities, capability_text
from zerolag.builder.models import Project
from zerolag.builder.prd import Prd, PrdView, diff_fields
from zerolag.builder.tools import STAYS_EMPLOYEE
from zerolag.connections.models import AgentAppPermission, Connection
from zerolag.employees.models import Employee, EmployeeRoutine
from zerolag.employees.plan import EmployeeNotBuilt, never_employee
from zerolag.generate import build as build_mod
from zerolag.generate import checks, templates
from zerolag.generate.cases import parse_cases
from zerolag.generate.runner import _template
from zerolag.runtime.target import TEMPLATE, stop_timeout

EMPLOYEE = {
    "role": {
        "name": "Inbox summariser",
        "goals": ["Keep me on top of unread email"],
        "instructions": "Every Monday summarise my unread email.",
    },
    "apps": [{"app": "gmail", "actions": None}],
    "routines": [
        {
            "key": "weekly_summary",
            "name": "Monday summary",
            "kind": "schedule",
            "cron": "0 8 * * 1",
            "timezone": "Asia/Kolkata",
            "instructions": "Every Monday summarise my unread email.",
        }
    ],
    "knowledgeBases": [],
    "approvals": "Anything it sends waits for your approval.",
}


def employee_prd(**over) -> dict:
    fields = {
        "name": "Inbox summariser",
        "job": "Summarises my unread email every Monday.",
        "template": "employee",
        "input": "Its Monday schedule, or a message in its chat",
        "output": "A short summary of unread email in its chat",
        "employee": EMPLOYEE,
    }
    return prd_input(**{**fields, **over})


# --- the PRD --------------------------------------------------------------------------------


def test_an_employee_plan_needs_its_employee_section():
    p = Prd.model_validate(employee_prd())
    assert p.template == "employee"
    assert p.employee is not None and p.employee.routines[0].cron == "0 8 * * 1"
    dumped = p.model_dump(by_alias=True, mode="json")
    assert dumped["employee"]["knowledgeBases"] == []
    assert Prd.model_validate(dumped) == p
    with pytest.raises(ValidationError, match="An AI employee needs its employee settings"):
        Prd.model_validate({**employee_prd(), "employee": None})


@pytest.mark.parametrize("template", ["chat", "io"])
def test_only_an_employee_has_an_employee_section(template):
    with pytest.raises(ValidationError, match="Only an AI employee has employee settings"):
        Prd.model_validate({**employee_prd(), "template": template})
    assert Prd.model_validate(prd_input(template=template)).employee is None


def test_an_employee_has_no_task_or_knowledge_and_no_tools_of_its_own():
    knowledge = {"ownDocuments": True, "purpose": "Answer from docs"}
    with pytest.raises(ValidationError, match="no task or knowledge section"):
        Prd.model_validate(employee_prd(knowledge=knowledge))
    task = {"shape": "research"}
    with pytest.raises(ValidationError, match="no task or knowledge section"):
        Prd.model_validate(employee_prd(task=task))
    # its tools come from the employee runtime, its apps from employee.apps
    assert Prd.model_validate(employee_prd(tools=["web_search"])).tools == []


def test_a_bad_routine_is_refused_in_the_plan():
    bad = {**EMPLOYEE, "routines": [{**EMPLOYEE["routines"][0], "cron": "every monday"}]}
    with pytest.raises(ValidationError, match="cron"):
        Prd.model_validate(employee_prd(employee=bad))


def test_diff_fields_sees_an_employee_change():
    old = Prd.model_validate(employee_prd())
    role = {**EMPLOYEE["role"], "name": "Inbox helper"}
    new = Prd.model_validate(employee_prd(employee={**EMPLOYEE, "role": role}))
    assert diff_fields(old, new) == ["employee"]


# --- the guards: an employee never reaches a template switch -----------------------------------


def _view(**over) -> PrdView:
    return PrdView.model_validate(
        {
            **employee_prd(**over),
            "modelTier": {"tier": "small", "reason": "r", "modelId": "anthropic/claude-haiku-5-5"},
            "version": 1,
        }
    )


def test_every_template_switch_raises_on_an_employee():
    assert never_employee("chat") == "chat"
    view = _view()
    calls = [
        lambda: never_employee("employee"),
        lambda: build_mod.build_timeout("employee"),
        lambda: templates.manifest("employee"),
        lambda: templates.render(view, {}),
        lambda: templates.context(view),
        lambda: checks.static(view, {}),
        lambda: parse_cases("- example: 0\n", template="employee"),
        lambda: _template({"agent.yaml": "template: employee@1.0\n"}),
        lambda: stop_timeout({"zerolag.role": "deployed", TEMPLATE: "employee"}),
    ]
    for call in calls:
        with pytest.raises(EmployeeNotBuilt):
            call()
    # the plain templates still pass through
    assert build_mod.build_timeout("chat") == build_mod.BUILD_TIMEOUT
    assert stop_timeout({"zerolag.role": "deployed", TEMPLATE: "task"}) > 0


# --- capabilities -----------------------------------------------------------------------------


def test_capabilities_build_employees_and_later_levels_still_decline(app):
    c = capabilities(app.state.catalog, app.state.provider_keys)
    assert c.employees == EMPLOYEES
    assert all(n.level != "Level 5" for n in c.not_yet)
    assert all("App integrations" not in n.feature for n in c.not_yet)
    # Teams were built in Level 9 plan 2: only Level 10 and later releases are left.
    assert [n.level for n in c.not_yet] == [
        "Level 10",
        "a later release",
        "a later release",
        "a later release",
    ]
    assert all("Improving" not in n.feature for n in c.not_yet)
    txt = capability_text(c)
    assert f"- {EMPLOYEES}" in txt
    assert txt.index(EMPLOYEES) < txt.index("Not yet:")
    assert "(Level 5)" not in txt
    assert "Memory across conversations" not in txt
    assert all("Learning" not in n.feature for n in c.not_yet)


# --- the builder: list_connections and a scripted turn ------------------------------------------


async def _owner_project(app, timezone: str | None = "Asia/Kolkata") -> tuple[str, str]:
    async with app.state.sessionmaker() as s:
        user = User(email=f"{uuid4().hex}@example.com", password_hash="x", timezone=timezone)
        s.add(user)
        await s.flush()
        s.add(
            Connection(
                owner_id=user.id,
                provider="composio",
                app="gmail",
                label="Work Gmail",
                provider_ref="ref-secret",
                status="active",
                secret_ciphertext="sealed",
            )
        )
        s.add(Connection(owner_id=user.id, provider="composio", app="slack", status="expired"))
        s.add(Connection(owner_id=user.id, provider="composio", app="notion", status="pending"))
        p = Project(owner_id=user.id, title="New agent", prompt="", status="conversing")
        s.add(p)
        await s.commit()
        return user.id, p.id


def _results(body: dict) -> list[str]:
    """The tool results the model got back in this request's last user message."""
    return [
        b["content"]
        for b in body["messages"][-1]["content"]
        if isinstance(b, dict) and b.get("type") == "tool_result"
    ]


async def test_the_builder_plans_an_employee_for_a_weekly_email_summary(app, upstream_mock):
    _, pid = await _owner_project(app)
    script = Script(
        upstream_mock,
        _msg([tool("list_connections", {})]),
        _msg([tool("show_summary", SUMMARY), tool("submit_prd", employee_prd())]),
    )
    p = await _turn(app, pid, "Every Monday summarise my unread email")
    assert p.status == "prd"
    first, second = script.bodies
    assert "list_connections" in {t["name"] for t in first["tools"]}
    system = first["system"] if isinstance(first["system"], str) else first["system"][0]["text"]
    assert "## AI employees" in system
    assert "the person's time zone, Asia/Kolkata" in system
    assert "Level 7" in system and "Requests beyond Level 4" not in system
    # names and status only: no ids, refs or secrets
    (listed,) = _results(second)
    assert json.loads(listed) == {
        "connections": [
            {"app": "gmail", "status": "connected"},
            {"app": "slack", "status": "needs reconnecting"},
            {"app": "notion", "status": "not finished connecting"},
        ]
    }
    for hidden in ("con_", "ref-secret", "sealed", "Work Gmail"):
        assert hidden not in listed
    (v1,) = await _versions(app, pid)
    view = PrdView.model_validate(v1.data)
    assert view.template == "employee" and view.tools == []
    assert view.employee is not None
    assert view.employee.routines[0].instructions == "Every Monday summarise my unread email."
    assert view.employee.apps[0].app == "gmail"


async def test_list_connections_takes_no_input(app, upstream_mock):
    _, pid = await _owner_project(app, timezone=None)
    script = Script(upstream_mock, _msg([tool("list_connections", {"app": "gmail"})]))
    await _turn(app, pid, "Every Monday summarise my unread email")
    assert _results(script.bodies[1]) == ["list_connections takes no input."]
    system = script.bodies[0]["system"]
    system = system if isinstance(system, str) else system[0]["text"]
    assert "the person's time zone, UTC" in system  # no timezone set yet


# --- approval activates, and the plan can change later ------------------------------------------


@pytest.fixture
async def c(app, monkeypatch):
    async def no_build(*args, **kwargs):
        raise AssertionError("an employee is never built")

    monkeypatch.setattr(build_mod, "run_build", no_build)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        r = await client.post("/api/auth/signup", json={"email": "e@example.com", "password": PW})
        assert r.status_code == 201
        yield client


async def test_approving_an_employee_activates_it_and_builds_nothing(c, app, upstream_mock):
    Script(upstream_mock, _msg([tool("submit_prd", employee_prd())]))
    d = (await c.post("/api/projects", json={"prompt": "Every Monday summarise my email"})).json()
    assert d["status"] == "prd" and d["prd"]["template"] == "employee"
    r = await c.post(f"/api/projects/{d['id']}/approve", json={})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "ready"
    assert body["build"] is None
    assert body["title"] == "Inbox summariser"
    async with app.state.sessionmaker() as s:
        employee = await s.scalar(select(Employee).where(Employee.project_id == d["id"]))
        assert employee is not None and employee.status == "active"
        assert employee.prd_version == 1
        routines = (
            await s.scalars(
                select(EmployeeRoutine).where(EmployeeRoutine.employee_id == employee.id)
            )
        ).all()
        assert [(r.key, r.cron, r.timezone) for r in routines] == [
            ("weekly_summary", "0 8 * * 1", "Asia/Kolkata")
        ]
        perms = (
            await s.scalars(
                select(AgentAppPermission.app).where(AgentAppPermission.agent_id == d["id"])
            )
        ).all()
        assert perms == ["gmail"]
    (v1,) = await _versions(app, d["id"])
    assert v1.approved_at is not None
    # approving again is refused like any approved plan
    again = await c.post(f"/api/projects/{d['id']}/approve", json={})
    assert again.status_code == 409


async def test_an_approved_employee_can_change_and_stays_an_employee(c, app, upstream_mock):
    Script(upstream_mock, _msg([tool("submit_prd", employee_prd())]))
    d = (await c.post("/api/projects", json={"prompt": "Every Monday summarise my email"})).json()
    assert (await c.post(f"/api/projects/{d['id']}/approve", json={})).status_code == 200

    # a change to a plain agent is refused; the model then keeps it an employee
    later = {**EMPLOYEE["routines"][0], "cron": "0 9 * * 1"}
    script = Script(
        upstream_mock,
        _msg([tool("submit_prd", prd_input())]),
        _msg([tool("submit_prd", employee_prd(employee={**EMPLOYEE, "routines": [later]}))]),
    )
    r = await c.post(f"/api/projects/{d['id']}/messages", json={"text": "Make it 9:00"})
    assert r.status_code == 200, r.text
    assert _results(script.bodies[1]) == [STAYS_EMPLOYEE]
    assert r.json()["status"] == "prd" and r.json()["prd"]["version"] == 2
    assert r.json()["prd"]["changed"] == ["employee"]

    assert (await c.post(f"/api/projects/{d['id']}/approve", json={})).status_code == 200
    async with app.state.sessionmaker() as s:
        employee = await s.scalar(select(Employee).where(Employee.project_id == d["id"]))
        assert employee.prd_version == 2
        routine = await s.scalar(
            select(EmployeeRoutine).where(EmployeeRoutine.employee_id == employee.id)
        )
        assert routine.cron == "0 9 * * 1"


async def test_a_new_plan_on_a_ready_employee_is_approved_once(c, app, upstream_mock):
    """v1 approved; a builder turn makes v2 with a changed routine. Approving v2 syncs the
    routine even when the project still reads `ready`; approving v2 again changes nothing."""
    Script(upstream_mock, _msg([tool("submit_prd", employee_prd())]))
    d = (await c.post("/api/projects", json={"prompt": "Every Monday summarise my email"})).json()
    url = f"/api/projects/{d['id']}/approve"
    assert (await c.post(url, json={})).status_code == 200
    later = {**EMPLOYEE["routines"][0], "cron": "0 10 * * 2", "name": "Tuesday summary"}
    Script(
        upstream_mock,
        _msg([tool("submit_prd", employee_prd(employee={**EMPLOYEE, "routines": [later]}))]),
    )
    r = await c.post(f"/api/projects/{d['id']}/messages", json={"text": "Tuesdays at 10"})
    assert r.json()["prd"]["version"] == 2
    async with app.state.sessionmaker() as s:  # as if the status never left `ready`
        p = await s.get(Project, d["id"])
        p.status = "ready"
        await s.commit()

    first = await c.post(url, json={})
    assert first.status_code == 200, first.text
    assert first.json()["status"] == "ready"

    async def state():
        async with app.state.sessionmaker() as s:
            e = await s.scalar(select(Employee).where(Employee.project_id == d["id"]))
            rows = (
                await s.scalars(select(EmployeeRoutine).where(EmployeeRoutine.employee_id == e.id))
            ).all()
            return e.prd_version, [(r.key, r.name, r.cron, r.updated_at) for r in rows]

    version, routines = await state()
    assert version == 2
    assert [(k, n, cron) for k, n, cron, _ in routines] == [
        ("weekly_summary", "Tuesday summary", "0 10 * * 2")
    ]
    again = await c.post(url, json={})
    assert again.status_code == 409
    assert await state() == (version, routines)


async def test_a_built_agent_still_cannot_change_after_approval(c, app, upstream_mock):
    """Only an employee's plan reopens: a ready agent keeps refusing turns."""
    Script(upstream_mock, _msg([tool("submit_prd", prd_input())]))
    d = (await c.post("/api/projects", json={"prompt": "An FAQ bot"})).json()
    async with app.state.sessionmaker() as s:
        p = await s.get(Project, d["id"])
        p.status = "ready"
        await s.commit()
    Script(upstream_mock, _msg([text("ok")], "end_turn"))
    r = await c.post(f"/api/projects/{d['id']}/messages", json={"text": "Change it"})
    assert r.status_code == 409


async def test_start_build_refuses_an_employee_plan(c, app, upstream_mock):
    Script(upstream_mock, _msg([tool("submit_prd", employee_prd())]))
    d = (await c.post("/api/projects", json={"prompt": "Every Monday summarise my email"})).json()
    async with app.state.sessionmaker() as s:
        p = await s.get(Project, d["id"])
        with pytest.raises(EmployeeNotBuilt):
            await build_mod.start_build(app, s, p, 1)
        assert not build_mod.build_running(d["id"])


# --- the Assistant offers the employee before doing recurring work -------------------------------


def test_the_assistant_offers_an_employee_before_doing_recurring_work():
    p = SYSTEM_PROMPT
    assert "call propose_employee first, before any plan" in p
    assert "and before doing any of the work" in p
    assert "every Monday" in p
    assert "Do the work once now only if the person also asks for that" in p
