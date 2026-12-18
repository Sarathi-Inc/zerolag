"""Setting an agent's skills from the Studio: a new plan version, put live with no builder call."""

from datetime import UTC, datetime

from sqlalchemy import select
from test_builder_employees import employee_prd
from test_generate_build import PRD, _login, settle
from test_runtime_preview import _ready_project
from test_sharing_routes import _join

from zerolag.builder.models import PrdVersion, Project
from zerolag.employees.identity import activate
from zerolag.employees.models import Employee
from zerolag.generate import build as build_mod
from zerolag.generate.models import Build
from zerolag.skills import library
from zerolag.skills.format import ParsedSkill


async def _skills(app, owner: str, versions: int = 2):
    async with app.state.sessionmaker() as s:
        for i in range(versions):
            await library.save(
                s,
                owner,
                ParsedSkill(name="lead-follow-up", description="d", body=f"v{i + 1}"),
                source="yours",
            )
        await s.commit()


def _capture(monkeypatch) -> list:
    """Approving starts a background build: record its slots and let it do nothing."""
    seen: list = []

    async def idle(app, project_id, build_id, slots=None, **kw):
        seen.append(slots)
        build_mod._running.discard(project_id)

    monkeypatch.setattr(build_mod, "run_build", idle)
    return seen


async def _plans(app, pid: str) -> list[PrdVersion]:
    async with app.state.sessionmaker() as s:
        return list(
            await s.scalars(
                select(PrdVersion).where(PrdVersion.project_id == pid).order_by(PrdVersion.version)
            )
        )


async def test_set_skills_new_plan_version_and_rebuild(app, monkeypatch):
    seen = _capture(monkeypatch)
    c, owner = await _login(app)
    await _skills(app, owner)
    pid, _bid = await _ready_project(app, owner)
    async with app.state.sessionmaker() as s:  # the agent's plan is approved and live
        (
            await s.scalar(select(PrdVersion).where(PrdVersion.project_id == pid))
        ).approved_at = datetime.now(UTC)
        await s.commit()

    r = await c.put(f"/api/agents/{pid}/skills", json=[{"name": "lead-follow-up", "version": 1}])
    assert r.status_code == 200, r.text
    assert r.json() == {"version": 2}
    plans = await _plans(app, pid)
    assert [p.version for p in plans] == [1, 2]
    assert plans[1].data["skills"] == [{"name": "lead-follow-up", "version": 1}]
    assert plans[1].data["skills"] != plans[0].data.get("skills")
    assert plans[1].approved_at is not None
    assert plans[1].data["name"] == PRD["name"]  # the rest of the plan is kept
    assert len(seen) == 1 and seen[0] is not None and "prompt.md" in seen[0]  # slots, no model
    async with app.state.sessionmaker() as s:
        builds = list(await s.scalars(select(Build).where(Build.project_id == pid)))
        assert sorted(b.prd_version for b in builds) == [1, 2]
        assert (await s.get(Project, pid)).status == "ready"  # the live version stays usable

    await settle()
    # an unknown skill or version is a plain 422; more than 20 is too
    r = await c.put(f"/api/agents/{pid}/skills", json=[{"name": "nope"}])
    assert r.status_code == 422, r.text
    assert "no skill called" in r.json()["detail"]
    r = await c.put(f"/api/agents/{pid}/skills", json=[{"name": "lead-follow-up", "version": 9}])
    assert r.status_code == 422 and "no version 9" in r.json()["detail"]
    many = [{"name": f"s{i}", "version": 1} for i in range(21)]
    r = await c.put(f"/api/agents/{pid}/skills", json=many)
    assert r.status_code == 422


async def test_set_skills_employee_moves_version(app):
    c, owner = await _login(app)
    await _skills(app, owner)
    data = {**employee_prd(), "modelTier": PRD["modelTier"], "version": 1, "changed": []}
    async with app.state.sessionmaker() as s:
        p = Project(owner_id=owner, title="Inbox", prompt="x", status="ready")
        s.add(p)
        await s.flush()
        s.add(
            PrdVersion(
                project_id=p.id, owner_id=owner, version=1, data=data, approved_at=datetime.now(UTC)
            )
        )
        await s.flush()
        await activate(s, p, 1)
        await s.commit()
        pid = p.id

    r = await c.put(f"/api/agents/{pid}/skills", json=[{"name": "lead-follow-up", "version": 2}])
    assert r.status_code == 200, r.text
    assert r.json() == {"version": 2}
    async with app.state.sessionmaker() as s:
        emp = await s.scalar(select(Employee).where(Employee.project_id == pid))
        assert emp.prd_version == 2
        assert (await s.get(Project, pid)).status == "ready"
    assert (await _plans(app, pid))[1].data["skills"] == [{"name": "lead-follow-up", "version": 2}]


async def test_collaborator_forbidden(app):
    owner, oid = await _login(app)
    await _skills(app, oid)
    pid, _bid = await _ready_project(app, oid)
    helper, _hid = await _join(app, owner, pid)
    r = await helper.put(f"/api/agents/{pid}/skills", json=[])
    assert r.status_code == 403
    stranger, _ = await _login(app)
    assert (await stranger.put(f"/api/agents/{pid}/skills", json=[])).status_code == 404
    assert len(await _plans(app, pid)) == 1
