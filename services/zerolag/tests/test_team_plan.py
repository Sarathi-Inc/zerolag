"""Level 9 plan 2, Task 1: the team plan model (a lead employee's `team` section), the
projects drafted as its members, and the team build table."""

from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from test_builder_employees import employee_prd
from test_builder_loop import prd_input

from zerolag.accounts.models import User
from zerolag.builder.models import Project
from zerolag.builder.prd import Prd, PrdView, TeamMember, TeamPlan
from zerolag.teams import MAX_NEW_MEMBERS, MAX_TEAM_MEMBERS
from zerolag.teams.models import TeamBuild

TOO_MANY_MEMBERS = "A team can have at most 8 members."
TOO_MANY_NEW = "A team plan can add at most 4 new agents at once."
TEAM_NEEDS_EMPLOYEE = "Only an AI employee can lead a team."


def _member(n: int, *, draft: bool = False) -> dict:
    ref = {"draftKey": f"new-{n}"} if draft else {"agentId": f"prj_{n}"}
    return {"role": f"Role {n}", "why": "It does this part.", **ref}


def _team(members: list[dict]) -> dict:
    return {"members": members, "how": "The lead asks each member for its part and checks it."}


async def _owner(app) -> str:
    async with app.state.sessionmaker() as s:
        user = User(email=f"{uuid4().hex}@example.com", password_hash="x")
        s.add(user)
        await s.commit()
        return user.id


def test_constants():
    assert (MAX_TEAM_MEMBERS, MAX_NEW_MEMBERS) == (8, 4)


def test_team_member_needs_one_ref():
    with pytest.raises(ValidationError):
        TeamMember.model_validate({"role": "Writer", "why": "Writes."})
    with pytest.raises(ValidationError):
        TeamMember.model_validate(
            {"role": "Writer", "why": "Writes.", "agentId": "prj_1", "draftKey": "writer"}
        )
    with pytest.raises(ValidationError):
        TeamMember.model_validate({"role": "Writer", "why": "Writes.", "draftKey": "Not Valid"})
    m = TeamMember.model_validate({"role": "Writer", "why": "Writes.", "draftKey": "writer"})
    assert (m.agent_id, m.draft_key) == (None, "writer")


def test_team_limits():
    with pytest.raises(ValidationError) as exc:
        TeamPlan.model_validate(_team([_member(n) for n in range(9)]))
    assert TOO_MANY_MEMBERS in str(exc.value)
    with pytest.raises(ValidationError) as exc:
        TeamPlan.model_validate(_team([_member(n, draft=True) for n in range(5)]))
    assert TOO_MANY_NEW in str(exc.value)
    with pytest.raises(ValidationError):
        TeamPlan.model_validate(_team([_member(1), _member(1)]))
    with pytest.raises(ValidationError):
        TeamPlan.model_validate(_team([_member(1, draft=True), _member(1, draft=True)]))
    with pytest.raises(ValidationError):
        TeamPlan.model_validate(_team([]))
    ok = TeamPlan.model_validate(
        _team([*(_member(n) for n in range(4)), *(_member(n, draft=True) for n in range(4))])
    )
    assert len(ok.members) == 8


def test_team_only_on_employee():
    team = _team([_member(1)])
    with pytest.raises(ValidationError) as exc:
        Prd.model_validate(prd_input(team=team))
    assert TEAM_NEEDS_EMPLOYEE in str(exc.value)
    prd = Prd.model_validate(employee_prd(team=team))
    assert prd.team is not None and prd.team.members[0].agent_id == "prj_1"
    dumped = prd.model_dump(by_alias=True)
    assert dumped["team"]["members"][0]["agentId"] == "prj_1"


def test_old_plans_still_validate():
    stored = {
        **prd_input(),
        "modelTier": {"tier": "small", "reason": "r", "modelId": "m"},
        "version": 1,
    }
    view = PrdView.model_validate(stored)
    assert view.team is None


async def test_project_team_lead_column(app):
    owner = await _owner(app)
    async with app.state.sessionmaker() as s:
        lead = Project(owner_id=owner, title="Lead", prompt="", status="prd")
        s.add(lead)
        await s.flush()
        child = Project(
            owner_id=owner,
            title="Writer",
            prompt="",
            status="prd",
            team_lead_id=lead.id,
            team_key="writer",
        )
        s.add(child)
        await s.commit()
        assert lead.team_lead_id is None and lead.team_key is None
        assert (child.team_lead_id, child.team_key) == (lead.id, "writer")
        await s.delete(lead)
        await s.commit()
        await s.refresh(child)
        assert child.team_lead_id is None  # SET NULL


async def test_team_key_unique_per_lead(app):
    owner = await _owner(app)
    async with app.state.sessionmaker() as s:
        lead = Project(owner_id=owner, title="Lead", prompt="", status="prd")
        other = Project(owner_id=owner, title="Other lead", prompt="", status="prd")
        s.add_all([lead, other])
        await s.flush()
        s.add(Project(owner_id=owner, title="A", prompt="", team_lead_id=lead.id, team_key="k"))
        s.add(Project(owner_id=owner, title="B", prompt="", team_lead_id=other.id, team_key="k"))
        # plain projects have neither
        s.add(Project(owner_id=owner, title="C", prompt=""))
        s.add(Project(owner_id=owner, title="D", prompt=""))
        await s.commit()
        s.add(Project(owner_id=owner, title="E", prompt="", team_lead_id=lead.id, team_key="k"))
        with pytest.raises(IntegrityError):
            await s.commit()


async def test_team_build_defaults(app):
    owner = await _owner(app)
    async with app.state.sessionmaker() as s:
        lead = Project(owner_id=owner, title="Lead", prompt="", status="building")
        s.add(lead)
        await s.flush()
        tb = TeamBuild(lead_project_id=lead.id, owner_id=owner, prd_version=1)
        s.add(tb)
        await s.commit()
        got = await s.scalar(select(TeamBuild).where(TeamBuild.lead_project_id == lead.id))
        assert got is not None
        assert got.id.startswith("tbd_")
        assert got.status == "building"
        assert got.steps == []
        assert got.error is None and got.ended_at is None
        assert got.created_at is not None
        got.status = "nope"
        with pytest.raises(IntegrityError):
            await s.commit()
