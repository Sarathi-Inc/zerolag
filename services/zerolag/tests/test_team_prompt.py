"""Level 9 plan 2, Task 3: the builder plans teams (its prompt's Teams section) and the
capability list says so; teams with agents outside Zerolag are not yet."""

from test_builder_loop import SUMMARY, Script, _msg, _project, _turn, _versions, prd_input, tool

from zerolag.builder.capabilities import TEAMS, capabilities, capability_text
from zerolag.builder.prompt import system_prompt

TEAMS_LINE = (
    "Teams: a lead AI employee that hands parts of its work to your other agents and AI "
    "employees, reusing the ones you have and building the missing ones."
)


async def test_teams_in_can_build_not_in_not_yet(app, client):
    assert TEAMS == TEAMS_LINE
    c = capabilities(app.state.catalog, app.state.provider_keys)
    assert c.teams == TEAMS_LINE
    assert all(n.feature != "Teams of agents" for n in c.not_yet)
    assert all(n.level != "Level 9" for n in c.not_yet)
    text = capability_text(c)
    assert f"- {TEAMS_LINE}" in text
    assert text.index(TEAMS_LINE) < text.index("Not yet:")
    body = (await client.get("/api/capabilities")).json()
    assert body["teams"] == TEAMS_LINE


def test_outside_teams_not_yet(app):
    c = capabilities(app.state.catalog, app.state.provider_keys)
    assert ("Teams with agents outside Zerolag", "a later release") in [
        (n.feature, n.level) for n in c.not_yet
    ]


def test_prompt_has_teams_section(app):
    caps = capability_text(capabilities(app.state.catalog, app.state.provider_keys))
    prompt = system_prompt(caps)
    assert "## Teams" in prompt
    teams = prompt[prompt.index("## Teams") :]
    teams = teams[: teams.index("\n## ", 1)]
    for phrase in (
        "list_agents",
        "submit_member_plan",
        "show_summary",
        "submit_prd",
        'template "employee"',
        "at most 8 members",
        "at most 4 new",
        "A single job stays one agent.",
        "can't be long-running task agents",
        "draftKey",
        "agentId",
    ):
        assert phrase in teams, phrase
    # routed from "How to work", and no longer declined
    work = prompt[prompt.index("## How to work") :]
    assert '"Teams" below' in work[: work.index("2. ")]
    beyond = prompt[prompt.index("## Requests beyond") :]
    assert "team of agents" not in beyond


async def test_single_agent_has_no_team(app, upstream_mock):
    _, pid = await _project(app)
    script = Script(
        upstream_mock,
        _msg([tool("show_summary", SUMMARY), tool("submit_prd", prd_input())]),
    )
    p = await _turn(app, pid, "An FAQ bot for my cafe")
    assert p.status == "prd"
    (v1,) = await _versions(app, pid)
    assert v1.data.get("team") is None
    system = script.bodies[0]["system"]
    system = system if isinstance(system, str) else system[0]["text"]
    assert "A single job stays one agent." in system
