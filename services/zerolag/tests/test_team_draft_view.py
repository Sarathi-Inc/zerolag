"""Level 9 plan 2, Task 7: what the Studio needs to show a team plan. A lead's draft carries
`team` (each member's name, kind, whether it is new, a new member's full plan, and whether it
is ready to be asked); a drafted member's draft names its lead; the team build's steps name
each member's agent."""

from test_builder_employees import employee_prd
from test_generate_build import _login, settle
from test_team_build import _ids, _reused_chat, _team_lead, fake  # noqa: F401
from test_team_builder_tools import _io, _new, _reuse

from zerolag.builder.models import Project


async def test_lead_draft_shows_reused_and_new_members(app, fake):  # noqa: F811
    c, oid = await _login(app)
    chat = await _reused_chat(app, oid, deployed="none", title="Helpdesk")
    lead_id = await _team_lead(app, oid, [_reuse(chat), _new("a")], {"a": _io("Writer")})
    ids = await _ids(app, lead_id)
    body = (await c.get(f"/api/projects/{lead_id}")).json()
    team = body["team"]
    assert [m["new"] for m in team] == [False, True]
    reused, new = team
    assert reused == {
        "role": "Helper",
        "why": "It already does this.",
        "new": False,
        "agentId": chat,
        "name": "Helpdesk name",
        "template": "chat",
        "found": True,
        "ready": False,
        "plan": None,
    }
    assert new["agentId"] == ids["a"] and new["name"] == "Writer"
    assert new["template"] == "io" and new["found"] is True and new["ready"] is False
    assert new["plan"]["name"] == "Writer" and new["plan"]["job"] == "Writer does one thing."
    assert body["teamLead"] is None
    await c.aclose()


async def test_member_draft_names_its_lead(app, fake):  # noqa: F811
    c, oid = await _login(app)
    lead_id = await _team_lead(app, oid, [_new("a")], {"a": _io("Writer")})
    ids = await _ids(app, lead_id)
    body = (await c.get(f"/api/projects/{ids['a']}")).json()
    assert body["team"] is None
    assert body["teamLead"]["id"] == lead_id
    assert body["teamLead"]["name"] == employee_prd()["name"]
    await c.aclose()


async def test_missing_reused_member_is_marked(app, fake):  # noqa: F811
    c, oid = await _login(app)
    chat = await _reused_chat(app, oid)
    lead_id = await _team_lead(app, oid, [_reuse(chat)], {})
    async with app.state.sessionmaker() as db:
        await db.delete(await db.get(Project, chat))
        await db.commit()
    member = (await c.get(f"/api/projects/{lead_id}")).json()["team"][0]
    assert member["found"] is False and member["name"] is None
    await c.aclose()


async def test_team_build_steps_name_the_agent(app, fake):  # noqa: F811
    c, oid = await _login(app)
    chat = await _reused_chat(app, oid)
    lead_id = await _team_lead(app, oid, [_new("a"), _reuse(chat)], {"a": _io("Writer")})
    ids = await _ids(app, lead_id)
    await c.post(f"/api/projects/{lead_id}/approve", json={})
    await settle()
    steps = (await c.get(f"/api/projects/{lead_id}/team-build")).json()["steps"]
    assert [s["agentId"] for s in steps] == [ids["a"], chat]
    await c.aclose()
