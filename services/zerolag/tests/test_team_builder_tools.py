"""Level 9 plan 2, Task 2: the builder's team tools. `list_agents` shows the owner's agents a
team can use, `submit_member_plan` drafts each new member in its own child project, and
`submit_prd` checks a lead's team."""

from sqlalchemy import select
from test_builder_employees import employee_prd
from test_builder_loop import SUMMARY, Script, _msg, _turn, prd_input, tool
from test_handoffs_members import _agent, _employee, _user

from zerolag.builder.loop import MAX_CALLS, MAX_PRD_RETRIES
from zerolag.builder.models import PrdVersion, Project
from zerolag.builder.tools import TOOLS, dispatch
from zerolag.employees.identity import activate
from zerolag.teams import (
    MAX_NEW_MEMBERS,
    MAX_TEAM_MEMBERS,
    MEMBER_NOT_FOUND,
    NO_SUCH_DRAFT,
    TASK_MEMBER,
    TOO_MANY_DRAFTS,
)
from zerolag.teams.drafts import check_team, drafts_of


def _io(name: str = "Fact checker") -> dict:
    return prd_input(name=name, template="io", job=f"{name} does one thing.")


def _team(*members: dict) -> dict:
    return {"members": list(members), "how": "The lead asks each member and checks the answer."}


def _reuse(agent_id: str) -> dict:
    return {"role": "Helper", "why": "It already does this.", "agentId": agent_id}


def _new(key: str) -> dict:
    return {"role": "New helper", "why": "Nothing you have does this.", "draftKey": key}


async def _lead(db, owner, status: str = "conversing") -> Project:
    p = Project(owner_id=owner.id, title="Lead", prompt="A research team", status=status)
    db.add(p)
    await db.flush()
    return p


async def _call(app, db, project, name, data, collaborator=False):
    out = await dispatch(name, data, db=db, project=project, app=app, collaborator=collaborator)
    await db.commit()
    return out


def test_tools_are_offered():
    names = [t["name"] for t in TOOLS]
    assert "list_agents" in names and "submit_member_plan" in names
    member = next(t for t in TOOLS if t["name"] == "submit_member_plan")
    assert member["input_schema"]["required"] == ["key", "plan"]
    assert member["input_schema"]["properties"]["key"]["pattern"] == "^[a-z0-9-]{1,40}$"


async def test_list_agents_lists_owned_usable_agents(app):
    async with app.state.sessionmaker() as db:
        owner = await _user(db)
        stranger = await _user(db, "x@example.com")
        lead = await _lead(db, owner)
        empty = await _call(app, db, lead, "list_agents", {})
        assert empty.result == "You have no agents yet." and not empty.is_error
        e1 = await _employee(db, owner, "Researcher")
        chat = await _agent(db, owner, "chat", "running", "Helpdesk")
        io = await _agent(db, owner, "io", "none", "Summary")
        task = await _agent(db, owner, "task", "running", "Digger")
        theirs = await _employee(db, stranger, "Theirs")
        await _call(app, db, lead, "submit_member_plan", {"key": "writer", "plan": _io("Writer")})
        out = await _call(app, db, lead, "list_agents", {})
        lines = out.result.splitlines()
        assert lines == [
            f"{e1} — Inbox helper (AI employee, ready): Researcher job",
            f"{chat} — Helpdesk name (agent, ready): Helpdesk job",
            f"{io} — Summary name (agent, not deployed yet): Summary job",
        ]
        for absent in (task, theirs, lead.id, "Writer"):
            assert absent not in out.result
        assert (await _call(app, db, lead, "list_agents", {"x": 1})).is_error


async def test_submit_member_plan_creates_and_updates_child(app):
    async with app.state.sessionmaker() as db:
        owner = await _user(db)
        lead = await _lead(db, owner)
        out = await _call(app, db, lead, "submit_member_plan", {"key": "checker", "plan": _io()})
        assert not out.is_error and not out.ends_turn and not out.messages
        out = await _call(
            app, db, lead, "submit_member_plan", {"key": "checker", "plan": _io("Checker two")}
        )
        assert not out.is_error and not out.ends_turn
        drafts = await drafts_of(db, lead.id)
        assert list(drafts) == ["checker"]
        child = drafts["checker"]
        assert child.owner_id == owner.id and child.kind == "agent"
        assert child.status == "prd" and child.title == "Checker two"
        assert child.team_lead_id == lead.id and child.team_key == "checker"
        versions = (
            await db.scalars(
                select(PrdVersion)
                .where(PrdVersion.project_id == child.id)
                .order_by(PrdVersion.version)
            )
        ).all()
        assert [v.version for v in versions] == [1, 2]
        assert versions[1].data["name"] == "Checker two"
        assert versions[1].submitted_by == "owner"
        assert versions[1].data["changed"] == ["name", "job"]
        # the lead itself is untouched
        await db.refresh(lead)
        assert lead.status == "conversing"


async def test_member_plan_rejects_task_and_nested_team(app):
    async with app.state.sessionmaker() as db:
        owner = await _user(db)
        lead = await _lead(db, owner)
        task = prd_input(
            template="task",
            task={"shape": "research"},
            tools=["web_search"],
        )
        out = await _call(app, db, lead, "submit_member_plan", {"key": "digger", "plan": task})
        assert out.is_error and out.result == TASK_MEMBER
        nested = employee_prd(team=_team(_new("x")))
        out = await _call(app, db, lead, "submit_member_plan", {"key": "sub", "plan": nested})
        assert out.is_error
        assert out.result == "A team member can't lead a team of its own."
        out = await _call(app, db, lead, "submit_member_plan", {"key": "Bad Key", "plan": _io()})
        assert out.is_error and "key" in out.result
        out = await _call(app, db, lead, "submit_member_plan", {"key": "ok", "plan": {"name": 1}})
        assert out.is_error and out.invalid
        assert await drafts_of(db, lead.id) == {}
        # an employee member is fine
        out = await _call(
            app, db, lead, "submit_member_plan", {"key": "inbox", "plan": employee_prd()}
        )
        assert not out.is_error


async def test_lead_plan_checks_members(app):
    async with app.state.sessionmaker() as db:
        owner = await _user(db)
        stranger = await _user(db, "x@example.com")
        lead = await _lead(db, owner)
        other_lead = await _lead(db, owner)
        chat = await _agent(db, owner, "chat", "running", "Helpdesk")
        task = await _agent(db, owner, "task", "running", "Digger")
        theirs = await _employee(db, stranger, "Theirs")
        await _call(
            app, db, other_lead, "submit_member_plan", {"key": "w", "plan": _io("Other writer")}
        )
        other_draft = (await drafts_of(db, other_lead.id))["w"]

        async def submit(*members):
            return await _call(app, db, lead, "submit_prd", employee_prd(team=_team(*members)))

        out = await submit(_reuse("prj_missing"))
        assert out.is_error and out.invalid and out.result == MEMBER_NOT_FOUND
        assert (await submit(_reuse(theirs))).result == MEMBER_NOT_FOUND
        assert (await submit(_reuse(lead.id))).result == MEMBER_NOT_FOUND
        assert (await submit(_reuse(other_draft.id))).result == MEMBER_NOT_FOUND
        assert (await submit(_reuse(task))).result == TASK_MEMBER
        assert (await submit(_new("nobody"))).result == NO_SUCH_DRAFT
        assert (
            await db.scalar(select(PrdVersion.id).where(PrdVersion.project_id == lead.id))
        ) is None

        await _call(app, db, lead, "submit_member_plan", {"key": "writer", "plan": _io("Writer")})
        out = await submit(_reuse(chat), _new("writer"))
        assert not out.is_error and out.ends_turn
        stored = await db.scalar(select(PrdVersion).where(PrdVersion.project_id == lead.id))
        assert [m.get("agentId") or m.get("draftKey") for m in stored.data["team"]["members"]] == [
            chat,
            "writer",
        ]
        assert await check_team(db, owner.id, lead.id, _parsed(chat, "writer")) is None


def _parsed(agent_id: str, key: str):
    from zerolag.builder.prd import TeamPlan

    return TeamPlan.model_validate(_team(_reuse(agent_id), _new(key)))


async def test_unnamed_drafts_dropped(app):
    async with app.state.sessionmaker() as db:
        owner = await _user(db)
        lead = await _lead(db, owner)
        for key in ("a", "b", "c"):
            await _call(app, db, lead, "submit_member_plan", {"key": key, "plan": _io(key)})
        built = (await drafts_of(db, lead.id))["c"]
        # c was built for an earlier approved version: dropping it keeps it, as a plain agent
        v = await db.scalar(select(PrdVersion).where(PrdVersion.project_id == built.id))
        v.approved_at = v.created_at
        built.status = "ready"
        await db.commit()
        dropped_id = (await drafts_of(db, lead.id))["b"].id

        out = await _call(app, db, lead, "submit_prd", employee_prd(team=_team(_new("a"))))
        assert not out.is_error
        assert list(await drafts_of(db, lead.id)) == ["a"]
        assert await db.get(Project, dropped_id) is None
        await db.refresh(built)
        assert built.team_lead_id is None and built.team_key is None

        # a plan without a team drops every unbuilt draft
        out = await _call(app, db, lead, "submit_prd", employee_prd())
        assert not out.is_error
        assert await drafts_of(db, lead.id) == {}


async def test_ready_chat_lead_stays_chat(app):
    async with app.state.sessionmaker() as db:
        owner = await _user(db)
        chat_id = await _agent(db, owner, "chat", "running", "Helpdesk")
        await db.commit()
        chat = await db.get(Project, chat_id)
        await db.execute(
            PrdVersion.__table__.update()
            .where(PrdVersion.project_id == chat_id)
            .values(approved_at=chat.created_at)
        )
        await db.commit()
        out = await _call(app, db, chat, "submit_member_plan", {"key": "w", "plan": _io()})
        assert out.is_error
        assert out.result == "To change what kind of agent this is, start a new agent."
        out = await _call(app, db, chat, "submit_prd", employee_prd(team=_team(_new("w"))))
        assert out.is_error


async def test_collaborator_member_plan_marked(app):
    async with app.state.sessionmaker() as db:
        owner = await _user(db)
        lead = await _lead(db, owner)
        out = await _call(
            app, db, lead, "submit_member_plan", {"key": "w", "plan": _io()}, collaborator=True
        )
        assert not out.is_error
        child = (await drafts_of(db, lead.id))["w"]
        v = await db.scalar(select(PrdVersion).where(PrdVersion.project_id == child.id))
        assert v.submitted_by == "collaborator"
        assert child.owner_id == owner.id


async def test_collaborator_sees_and_adds_only_the_teams_agents(app):
    async with app.state.sessionmaker() as db:
        owner = await _user(db)
        lead = await _lead(db, owner)
        named = await _agent(db, owner, "chat", "running", "Named")
        other = await _agent(db, owner, "chat", "running", "Other")
        await db.commit()
        out = await _call(app, db, lead, "list_agents", {}, collaborator=True)
        assert out.result == "You have no agents yet."
        out = await _call(
            app,
            db,
            lead,
            "submit_prd",
            employee_prd(team=_team(_reuse(named))),
            collaborator=True,
        )
        assert out.is_error
        assert out.result == "Only the agent's owner can add their other agents to a team."
        assert not (
            await _call(app, db, lead, "submit_prd", employee_prd(team=_team(_reuse(named))))
        ).is_error
        out = await _call(app, db, lead, "list_agents", {}, collaborator=True)
        assert named in out.result and other not in out.result


async def test_member_submits_dont_use_up_calls(app, upstream_mock):
    async with app.state.sessionmaker() as db:
        owner = await _user(db)
        lead = await _lead(db, owner)
        await db.commit()
        lead_id = lead.id
    keys = [f"m{n}" for n in range(MAX_NEW_MEMBERS)]
    responses = [_msg([tool("list_agents", {})])]
    responses += [
        _msg([tool("submit_member_plan", {"key": k, "plan": _io(f"Member {k}")})]) for k in keys
    ]
    responses += [_msg([tool("show_summary", SUMMARY)])]
    responses += [_msg([tool("submit_prd", employee_prd(team=_team(*(_new(k) for k in keys))))])]
    assert len(responses) > MAX_CALLS
    script = Script(upstream_mock, *responses)
    p = await _turn(app, lead_id, "A research team that writes and checks reports")
    assert p.status == "prd"
    assert len(script.bodies) == len(responses)
    async with app.state.sessionmaker() as db:
        stored = await db.scalar(select(PrdVersion).where(PrdVersion.project_id == lead_id))
        assert stored is not None and len(stored.data["team"]["members"]) == MAX_NEW_MEMBERS
        assert sorted(await drafts_of(db, lead_id)) == keys


async def test_member_submits_are_capped(app, upstream_mock):
    async with app.state.sessionmaker() as db:
        owner = await _user(db)
        lead = await _lead(db, owner)
        await db.commit()
        lead_id = lead.id
    responses = [
        _msg([tool("submit_member_plan", {"key": f"m{n}", "plan": _io(f"M{n}")})])
        for n in range(40)
    ]
    script = Script(upstream_mock, *responses)
    await _turn(app, lead_id, "A huge team")
    # past MAX_TEAM_MEMBERS new keys each submit is refused as invalid, so the retry limit ends
    # the turn, and no more than MAX_TEAM_MEMBERS drafts are left linked to the lead
    assert len(script.bodies) == MAX_TEAM_MEMBERS + MAX_PRD_RETRIES + 1
    async with app.state.sessionmaker() as db:
        assert len(await drafts_of(db, lead_id)) == MAX_TEAM_MEMBERS


# --- batch A review fixes ----------------------------------------------------------------------

NESTED = "A team member can't lead a team of its own."


async def test_a_drafts_own_chat_keeps_the_member_rules(app):
    async with app.state.sessionmaker() as db:
        owner = await _user(db)
        lead = await _lead(db, owner)
        await _call(app, db, lead, "submit_member_plan", {"key": "w", "plan": _io("Writer")})
        draft = (await drafts_of(db, lead.id))["w"]
        task = prd_input(template="task", task={"shape": "research"}, tools=["web_search"])
        out = await _call(app, db, draft, "submit_prd", task)
        assert out.is_error and out.result == TASK_MEMBER
        out = await _call(app, db, draft, "submit_prd", employee_prd(team=_team(_new("x"))))
        assert out.is_error and out.result == NESTED
        out = await _call(app, db, draft, "submit_member_plan", {"key": "x", "plan": _io()})
        assert out.is_error and out.result == NESTED
        assert await drafts_of(db, draft.id) == {}
        # a plain change in its own chat is still fine
        out = await _call(app, db, draft, "submit_prd", _io("Writer two"))
        assert not out.is_error


async def test_check_team_reads_each_drafts_latest_plan(app):
    async with app.state.sessionmaker() as db:
        owner = await _user(db)
        lead = await _lead(db, owner)
        await _call(app, db, lead, "submit_member_plan", {"key": "w", "plan": _io("Writer")})
        draft = (await drafts_of(db, lead.id))["w"]
        # a plan written straight into the table (around the tools) is still caught
        for data, sentence in (
            ({"template": "task", "name": "T", "job": "j"}, TASK_MEMBER),
            ({"template": "employee", "name": "E", "job": "j", "team": {"members": []}}, NESTED),
        ):
            latest = await db.scalar(
                select(PrdVersion)
                .where(PrdVersion.project_id == draft.id)
                .order_by(PrdVersion.version.desc())
                .limit(1)
            )
            db.add(
                PrdVersion(
                    project_id=draft.id, owner_id=owner.id, version=latest.version + 1, data=data
                )
            )
            await db.commit()
            out = await _call(app, db, lead, "submit_prd", employee_prd(team=_team(_new("w"))))
            assert out.is_error and out.result == sentence


async def test_another_leads_member_is_not_reusable(app):
    async with app.state.sessionmaker() as db:
        owner = await _user(db)
        lead_a = await _lead(db, owner)
        lead_b = await _lead(db, owner)
        # a member built for lead A's team: a ready chat agent that keeps its link to A
        member = await _agent(db, owner, "chat", "running", "A's writer")
        employee_member = await _employee(db, owner, "A's researcher")
        free = await _agent(db, owner, "chat", "running", "Free")
        for n, pid in enumerate((member, employee_member)):
            p = await db.get(Project, pid)
            p.team_lead_id, p.team_key = lead_a.id, f"k{n}"
        await db.commit()
        out = await _call(app, db, lead_b, "list_agents", {})
        assert member not in out.result and employee_member not in out.result
        assert free in out.result
        for pid in (member, employee_member):
            out = await _call(app, db, lead_b, "submit_prd", employee_prd(team=_team(_reuse(pid))))
            assert out.is_error and out.result == MEMBER_NOT_FOUND
        assert not (
            await _call(app, db, lead_b, "submit_prd", employee_prd(team=_team(_reuse(free))))
        ).is_error


async def test_collaborator_lead_submit_drops_unnamed_drafts(app):
    async with app.state.sessionmaker() as db:
        owner = await _user(db)
        lead = await _lead(db, owner)
        for key in ("a", "b", "c"):
            await _call(app, db, lead, "submit_member_plan", {"key": key, "plan": _io(key)})
        approved = (await drafts_of(db, lead.id))["c"]
        v = await db.scalar(select(PrdVersion).where(PrdVersion.project_id == approved.id))
        v.approved_at = v.created_at
        approved.status = "ready"
        await db.commit()
        dropped_id = (await drafts_of(db, lead.id))["b"].id
        # the owner's team plan is approved (the lead is an AI employee; a collaborator can't
        # make one), then the collaborator changes the team
        assert not (
            await _call(app, db, lead, "submit_prd", employee_prd(team=_team(*map(_new, "abc"))))
        ).is_error
        await activate(db, lead, 1)
        lead.status = "ready"
        await db.commit()
        out = await _call(
            app, db, lead, "submit_prd", employee_prd(team=_team(_new("a"))), collaborator=True
        )
        assert not out.is_error, out.result
        assert list(await drafts_of(db, lead.id)) == ["a"]
        assert await db.get(Project, dropped_id) is None
        await db.refresh(approved)
        assert approved.team_lead_id is None and approved.team_key is None


# --- final review fixes ------------------------------------------------------------------------


def test_member_plan_schema_is_slim():
    """The member's plan isn't the whole plan schema again (it is checked on the server)."""
    member = next(t for t in TOOLS if t["name"] == "submit_member_plan")
    plan = member["input_schema"]["properties"]["plan"]
    assert plan == {
        "type": "object",
        "description": "A complete plan, the same shape as submit_prd's input.",
    }


async def test_member_plan_refuses_a_ninth_draft(app):
    async with app.state.sessionmaker() as db:
        owner = await _user(db)
        lead = await _lead(db, owner)
        keys = [f"m{n}" for n in range(MAX_TEAM_MEMBERS)]
        for key in keys:
            out = await _call(app, db, lead, "submit_member_plan", {"key": key, "plan": _io(key)})
            assert not out.is_error
        out = await _call(app, db, lead, "submit_member_plan", {"key": "extra", "plan": _io()})
        assert out.is_error and out.invalid and out.result == TOO_MANY_DRAFTS
        assert sorted(await drafts_of(db, lead.id)) == keys
        # an existing key can still be redrafted
        out = await _call(app, db, lead, "submit_member_plan", {"key": "m0", "plan": _io("M0b")})
        assert not out.is_error


async def test_swap_a_member_in_a_full_new_team(app):
    async with app.state.sessionmaker() as db:
        owner = await _user(db)
        lead = await _lead(db, owner)
        for key in "abcd":
            await _call(app, db, lead, "submit_member_plan", {"key": key, "plan": _io(key)})
        out = await _call(app, db, lead, "submit_prd", employee_prd(team=_team(*map(_new, "abcd"))))
        assert not out.is_error
        out = await _call(app, db, lead, "submit_member_plan", {"key": "x", "plan": _io("x")})
        assert not out.is_error
        out = await _call(app, db, lead, "submit_prd", employee_prd(team=_team(*map(_new, "abdx"))))
        assert not out.is_error
        assert sorted(await drafts_of(db, lead.id)) == ["a", "b", "d", "x"]
