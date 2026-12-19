"""Build from your own AI tool, plan 1 (final review): a narrow token never sees an agent out
of its reach, in any `/v1` read. The one agent it reaches leads a team whose member is out of
reach; both have approvals, usage, feedback and app permissions."""

# ruff: noqa: F811

import re

from sqlalchemy import select
from test_approvals_routes import _make as _approval
from test_feedback_inbox import _add as _feedback
from test_generate_build import _login, _project
from test_outside_routes import _auth
from test_personal_tokens import _make as _make_token
from test_public_api_activity import _connections, _key, _spend, agent_runs  # noqa: F401
from test_public_api_agents import _version

from zerolag.builder.models import PrdVersion, Project
from zerolag.connections.models import AgentAppPermission
from zerolag.public_api import core

FILL = {
    "project_id": None,
    "run": "run_1",
    "task": "tsk_1",
    "task_id": "etk_1",
    "turn": "trn_1",
    "request_id": "trq_1",
    "name": "no-such-skill",
}  # project_id: the lead


async def _narrow_world(app) -> tuple[str, str, list[str], str]:
    """(lead, the token's plaintext, the out-of-reach ids, the owner)."""
    _c, oid = await _login(app)
    lead = await _project(app, oid, status="ready")
    member = await _project(app, oid, status="ready")
    other = await _project(app, oid, status="ready")
    for pid in (lead, member, other):
        await _version(app, pid, oid)
        await _approval(app, oid, pid)
        await _spend(app, oid, pid, "0.5")
        await _feedback(app, pid, oid, 1)
    await _connections(app, oid, lead)
    async with app.state.sessionmaker() as s:
        for pid in (member, other):
            s.add(AgentAppPermission(agent_id=pid, app="gmail", actions=["GMAIL_FETCH"]))
        v = await s.scalar(
            select(PrdVersion)
            .where(PrdVersion.project_id == lead)
            .order_by(PrdVersion.version.desc())
        )
        team = {"members": [{"role": "r", "why": "w", "agentId": member}], "how": "h"}
        v.data = {**v.data, "team": team}
        row = await s.get(Project, member)
        row.team_lead_id, row.team_key = lead, "k"
        await s.commit()
    _t, plain = await _make_token(
        app,
        oid,
        permissions=["read:sensitive", "build", "use", "delegate"],
        all_agents=False,
        project_ids=[lead],
    )
    return lead, plain, [member, other], oid


async def test_no_read_names_an_agent_out_of_reach(app, client, agent_runs):
    lead, plain, hidden, _oid = await _narrow_world(app)
    paths = [path for (method, path) in core.CALLS if method == "GET"]
    assert paths, "no /v1 reads declared"
    seen = 0
    for path in paths:
        url = re.sub(r"\{(\w+)\}", lambda m: FILL[m.group(1)] or lead, path)
        r = await client.get(url, headers=_auth(plain))
        assert r.status_code in (200, 404), (url, r.status_code, r.text)
        for pid in hidden:
            assert pid not in r.text, (url, pid)
        seen += r.status_code == 200
    # at most "no improvement yet" style 404s, the unknown turn's, the unknown skill's and the
    # unknown token task's
    assert seen >= len(paths) - 5
    # and asked by name, an out-of-reach agent is the same 404 everywhere
    for path in paths:
        if "{project_id}" not in path:
            continue
        for pid in hidden:
            url = re.sub(r"\{(\w+)\}", lambda m, p=pid: FILL[m.group(1)] or p, path)
            r = await client.get(url, headers=_auth(plain))
            assert r.status_code == 404, (url, r.text)
            assert pid not in r.text


async def test_a_real_turn_names_no_agent_out_of_reach(app, client, agent_runs):
    from zerolag.assistant import runtime as jobs
    from zerolag.builder.models import BuilderTurn
    from zerolag.outside.models import PersonalToken

    lead, plain, hidden, oid = await _narrow_world(app)
    async with app.state.sessionmaker() as s:
        token = await s.scalar(select(PersonalToken).where(PersonalToken.owner_id == oid))
        turn = BuilderTurn(
            project_id=lead,
            owner_id=oid,
            token_id=token.id,
            status="done",
            input_json=jobs.seal({"text": "x"}, app.state.settings),
            messages_before=0,
        )
        s.add(turn)
        await s.commit()
    r = await client.get(f"/v1/agents/{lead}/turns/{turn.id}", headers=_auth(plain))
    assert r.status_code == 200, r.text
    for pid in hidden:
        assert pid not in r.text
