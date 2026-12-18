"""Plans pin skills; the builder lists them and checks every pin."""

import json

import pytest
from pydantic import ValidationError
from sqlalchemy import select
from test_prd import make, prd_data

from zerolag.accounts.models import User
from zerolag.builder.models import PrdVersion, Project
from zerolag.builder.prd import PrdView
from zerolag.builder.tools import dispatch
from zerolag.public_api.risk import risky_additions
from zerolag.skills import library
from zerolag.skills.format import ParsedSkill


async def _user(s, n) -> str:
    u = User(email=f"{n}@x.io", password_hash="x")
    s.add(u)
    await s.flush()
    return u.id


async def _setup(app):
    """Two owners; the first has two skills (one with two versions) and an empty project."""
    async with app.state.sessionmaker() as s:
        o, other = await _user(s, "o"), await _user(s, "other")
        for name, body in [
            ("lead-follow-up", "v1"),
            ("lead-follow-up", "v2"),
            ("inbox-triage", "x"),
        ]:
            await library.save(
                s, o, ParsedSkill(name=name, description=f"{name} d", body=body), source="yours"
            )
        await library.save(
            s, other, ParsedSkill(name="secret-skill", description="s", body="b"), source="yours"
        )
        p = Project(owner_id=o, title="t", prompt="p", status="prd")
        s.add(p)
        await s.flush()
        await s.commit()
        return o, p.id


async def _submit(app, pid, name="submit_prd", collaborator=False, **over):
    async with app.state.sessionmaker() as s:
        project = await s.get(Project, pid)
        out = await dispatch(
            name, prd_data(**over), db=s, project=project, app=app, collaborator=collaborator
        )
        await s.commit()
        return out


def test_skills_default_empty_and_validated():
    assert make().skills == []
    assert make(skills=[{"name": "a"}]).skills[0].version is None
    for bad in (
        [{"name": "a", "extra": 1}],
        [{"name": "a"}, {"name": "a"}],
        [{"name": f"s{i}"} for i in range(21)],
    ):
        with pytest.raises(ValidationError):
            make(skills=bad)


async def test_unknown_skill_refused(app):
    _, pid = await _setup(app)
    out = await _submit(app, pid, skills=[{"name": "nope"}])
    assert out.is_error and out.result == 'There\'s no skill called "nope".'
    out = await _submit(app, pid, skills=[{"name": "secret-skill"}])  # another owner's
    assert out.is_error
    out = await _submit(app, pid, skills=[{"name": "lead-follow-up", "version": 9}])
    assert out.is_error and "version 9" in out.result


async def test_version_filled_with_latest(app):
    _, pid = await _setup(app)
    out = await _submit(
        app, pid, skills=[{"name": "lead-follow-up"}, {"name": "inbox-triage", "version": 1}]
    )
    assert not out.is_error, out.result
    async with app.state.sessionmaker() as s:
        row = (
            await s.execute(PrdVersion.__table__.select().where(PrdVersion.project_id == pid))
        ).first()
        data = PrdView.model_validate(row.data).model_dump(by_alias=True, mode="json")
    assert row.data["skills"] == [
        {"name": "lead-follow-up", "version": 2},
        {"name": "inbox-triage", "version": 1},
    ]
    assert data["skills"][0]["version"] == 2


async def test_more_than_20_refused(app):
    _, pid = await _setup(app)
    out = await _submit(app, pid, skills=[{"name": f"s{i}"} for i in range(21)])
    assert out.is_error and out.invalid


async def test_member_plan_checks_skills(app):
    _, pid = await _setup(app)
    async with app.state.sessionmaker() as s:
        project = await s.get(Project, pid)
        out = await dispatch(
            "submit_member_plan",
            {"key": "m1", "plan": prd_data(skills=[{"name": "nope"}])},
            db=s,
            project=project,
            app=app,
        )
    assert out.is_error and "nope" in out.result


async def test_list_skills_lists_owner_and_zerolag_only(app):
    o, pid = await _setup(app)
    async with app.state.sessionmaker() as s:
        s.add(
            library.Skill(owner_id=None, name="research-brief", description="r", source="zerolag")
        )
        await s.flush()
        sk = await library.get(s, o, "research-brief")
        s.add(
            library.SkillVersion(
                skill_id=sk.id, version=1, description="r", body="b", files={}, author="owner"
            )
        )
        await s.commit()
        project = await s.get(Project, pid)
        out = await dispatch("list_skills", {}, db=s, project=project, app=app)
        bad = await dispatch("list_skills", {"x": 1}, db=s, project=project, app=app)
    listed = json.loads(out.result)
    assert {r["name"] for r in listed} == {"lead-follow-up", "inbox-triage", "research-brief"}
    assert "secret-skill" not in out.result
    assert next(r for r in listed if r["name"] == "lead-follow-up") == {
        "name": "lead-follow-up",
        "description": "lead-follow-up d",
        "source": "yours",
        "version": 2,
    }
    assert "v1" not in out.result and bad.is_error


async def test_collaborator_list_skills_shows_only_plan_skills(app):
    _, pid = await _setup(app)
    assert not (await _submit(app, pid, skills=[{"name": "inbox-triage"}])).is_error
    async with app.state.sessionmaker() as s:
        project = await s.get(Project, pid)
        out = await dispatch("list_skills", {}, db=s, project=project, app=app, collaborator=True)
    assert [r["name"] for r in json.loads(out.result)] == ["inbox-triage"]
    # and a collaborator can't attach another
    out = await _submit(
        app, pid, collaborator=True, skills=[{"name": "inbox-triage"}, {"name": "lead-follow-up"}]
    )
    assert out.is_error


def test_risky_additions_names_new_skill():
    before = {"skills": [{"name": "inbox-triage", "version": 1}]}
    after = {
        "skills": [{"name": "inbox-triage", "version": 1}, {"name": "lead-follow-up", "version": 2}]
    }
    assert risky_additions(before, after) == ['uses the skill "lead-follow-up"']
    assert risky_additions(None, after) == [
        'uses the skill "inbox-triage"',
        'uses the skill "lead-follow-up"',
    ]
    assert risky_additions(after, after) == []


async def test_pins_are_sticky_on_resubmit(app):
    o, pid = await _setup(app)
    assert not (await _submit(app, pid, skills=[{"name": "lead-follow-up", "version": 1}])).is_error
    async with app.state.sessionmaker() as s:
        await library.save(
            s, o, ParsedSkill(name="lead-follow-up", description="d", body="v3"), source="yours"
        )
        await s.commit()
    out = await _submit(app, pid, skills=[{"name": "lead-follow-up"}, {"name": "inbox-triage"}])
    assert not out.is_error, out.result
    async with app.state.sessionmaker() as s:
        latest = await s.scalar(
            select(PrdVersion)
            .where(PrdVersion.project_id == pid)
            .order_by(PrdVersion.version.desc())
        )
    assert latest.data["skills"] == [
        {"name": "lead-follow-up", "version": 1},
        {"name": "inbox-triage", "version": 1},
    ]
