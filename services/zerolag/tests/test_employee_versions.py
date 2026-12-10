"""Level 7 plan 4, Task 1: AI employees' versions (plan version + learned rules) and the
learned rules in the employee's prompt."""

from sqlalchemy import delete, select
from test_employees import _employee, _owner, _plan, _reactivate

from zerolag.assistant import runtime as jobs
from zerolag.builder.models import Project
from zerolag.employees import spec as employee_spec
from zerolag.employees.models import Employee
from zerolag.employees.plan import EmployeePlan
from zerolag.employees.prompt import system_prompt
from zerolag.versions import store
from zerolag.versions.models import AgentVersion

RULE = "- Always sign off as the team."


async def _versions(app, project_id: str) -> list[AgentVersion]:
    async with app.state.sessionmaker() as db:
        rows = await db.scalars(
            select(AgentVersion)
            .where(AgentVersion.project_id == project_id)
            .order_by(AgentVersion.number)
        )
        return list(rows)


async def _add(app, employee: Employee, rules: str, kind: str = "improve") -> AgentVersion:
    async with app.state.sessionmaker() as db:
        version = await store.add_employee_version(
            db,
            employee.project_id,
            employee.owner_id,
            employee.prd_version,
            rules,
            kind,
            summary="Learned a rule." if kind == "improve" else None,
        )
        await db.commit()
        return version


async def test_activate_creates_v1_then_plan_change_keeps_rules(app):
    owner = await _owner(app)
    employee = await _employee(app, owner)
    (v1,) = await _versions(app, employee.project_id)
    assert (v1.number, v1.kind, v1.rules, v1.prd_version, v1.build_id) == (1, "plan", "", 1, None)

    await _add(app, employee, RULE)
    employee = await _reactivate(app, employee, _plan())
    versions = await _versions(app, employee.project_id)
    assert [v.number for v in versions] == [1, 2, 3]
    v3 = versions[-1]
    assert (v3.kind, v3.prd_version, v3.rules) == ("plan", 2, RULE)
    assert v3.summary == "Built from plan version 2 (learned rules kept)."
    async with app.state.sessionmaker() as db:
        assert await store.employee_rules(db, employee.project_id) == RULE


async def test_plan_change_while_pinned_keeps_pinned_rules(app):
    """A plan change while an older version is pinned carries the pinned version's rules (not
    the latest's) into the new version, and clears the pin."""
    owner = await _owner(app)
    employee = await _employee(app, owner)
    pinned = await _add(app, employee, RULE)
    await _add(app, employee, "- A later rule.")
    async with app.state.sessionmaker() as db:
        (await db.get(Project, employee.project_id)).current_version_id = pinned.id
        await db.commit()
    employee = await _reactivate(app, employee, _plan())
    newest = (await _versions(app, employee.project_id))[-1]
    assert (newest.number, newest.kind, newest.prd_version, newest.rules) == (4, "plan", 2, RULE)
    async with app.state.sessionmaker() as db:
        assert (await db.get(Project, employee.project_id)).current_version_id is None
        assert await store.employee_rules(db, employee.project_id) == RULE


def test_employee_prompt_has_learned_rules():
    plan = EmployeePlan.model_validate(_plan())
    text = system_prompt(plan, rules="- Be brief.")
    assert "## Learned rules" in text and "- Be brief." in text
    at = text.index("- Be brief.")
    assert text.index("# Your instructions") < at < text.index("# What needs approval")
    assert text.index("Summarise my unread emails.") < at
    assert "## Learned rules" not in system_prompt(plan, rules="")
    assert "## Learned rules" not in system_prompt(plan, rules="   ")


async def test_job_spec_uses_pinned_version_rules(app):
    owner = await _owner(app)
    employee = await _employee(app, owner)
    v2 = await _add(app, employee, "- Rule of version two.")
    v3 = await _add(app, employee, "- Rule of version three.")
    assert (v2.number, v3.number) == (2, 3)
    ctx = jobs.JobContext(
        app, "asj_none", owner, employee.chat_thread_id, employee.project_id, employee_spec.KIND
    )
    prompt = (await employee_spec.build(ctx)).system_prompt
    assert "- Rule of version three." in prompt and "- Rule of version two." not in prompt

    async with app.state.sessionmaker() as db:
        (await db.get(Project, employee.project_id)).current_version_id = v2.id
        await db.commit()
    prompt = (await employee_spec.build(ctx)).system_prompt
    assert "- Rule of version two." in prompt and "- Rule of version three." not in prompt


async def test_current_build_none_for_employee_version(app):
    owner = await _owner(app)
    employee = await _employee(app, owner)
    async with app.state.sessionmaker() as db:
        assert await store.current_version(db, employee.project_id) is not None
        assert await store.current_build(db, employee.project_id) is None


async def test_ensure_employee_version_for_existing_employee(app):
    owner = await _owner(app)
    employee = await _employee(app, owner)
    employee = await _reactivate(app, employee, _plan())
    async with app.state.sessionmaker() as db:  # as made before employees had versions
        await db.execute(delete(AgentVersion).where(AgentVersion.project_id == employee.project_id))
        await db.commit()
    async with app.state.sessionmaker() as db:
        row = await db.get(Employee, employee.id)
        first = await store.ensure_employee_version(db, row)
        await db.commit()
        assert (first.number, first.kind, first.prd_version, first.rules) == (1, "plan", 2, "")
    async with app.state.sessionmaker() as db:
        row = await db.get(Employee, employee.id)
        again = await store.ensure_employee_version(db, row)
        assert again.id == first.id
    assert len(await _versions(app, employee.project_id)) == 1
