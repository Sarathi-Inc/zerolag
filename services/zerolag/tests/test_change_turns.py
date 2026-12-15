from datetime import UTC, datetime

import pytest
from tests.test_builder_loop import (
    Script,
    _fresh,
    _msg,
    _project,
    _turn,
    _versions,
    prd_input,
    text,
    tool,
)

from zerolag.builder.change import waiting_change
from zerolag.builder.loop import BusyError, WrongStateError
from zerolag.builder.models import PrdVersion, Project
from zerolag.builder.prd import Prd, PrdView, tier_for
from zerolag.builder.prompt import system_prompt
from zerolag.builder.tools import TYPE_STAYS
from zerolag.generate.models import Build


async def _built(app, status="ready", template="chat", build_status="ready") -> str:
    """A project with an approved plan (version 1) and a build."""
    owner, pid = await _project(app, status=status)
    prd = Prd.model_validate(prd_input(template=template))
    tier = tier_for(prd, app.state.catalog, app.state.provider_keys)
    view = PrdView(**prd.model_dump(by_alias=False), model_tier=tier, version=1, changed=[])
    async with app.state.sessionmaker() as s:
        s.add(Build(project_id=pid, owner_id=owner, prd_version=1, status=build_status))
        s.add(
            PrdVersion(
                project_id=pid,
                owner_id=owner,
                version=1,
                data=view.model_dump(by_alias=True, mode="json"),
                approved_at=datetime.now(UTC),
            )
        )
        await s.commit()
    return pid


async def test_a_built_agent_accepts_a_turn(app, upstream_mock):
    pid = await _built(app)
    script = Script(upstream_mock, _msg([text("Sure.")], "end_turn"))
    p = await _turn(app, pid, "make it formal")
    assert len(script.bodies) == 1
    assert p.messages[-1]["text"] == "Sure."


async def test_a_turn_on_a_built_agent_whose_last_build_failed_runs(app, upstream_mock):
    pid = await _built(app, status="build_failed")
    async with app.state.sessionmaker() as s:
        p = await s.get(Project, pid)
        s.add(Build(project_id=pid, owner_id=p.owner_id, prd_version=2, status="build_failed"))
        await s.commit()
    script = Script(upstream_mock, _msg([text("Sure.")], "end_turn"))
    await _turn(app, pid, "make it formal")
    assert len(script.bodies) == 1


async def test_submit_on_a_built_agent_adds_a_draft_and_keeps_status_ready(app, upstream_mock):
    pid = await _built(app)
    Script(upstream_mock, _msg([tool("submit_prd", prd_input(tone="Formal"))]))
    p = await _turn(app, pid, "make it formal")
    assert p.status == "ready"
    assert (await _fresh(app, pid)).status == "ready"
    _, v2 = await _versions(app, pid)
    assert v2.version == 2 and v2.approved_at is None


async def test_a_second_change_replaces_the_waiting_one(app, upstream_mock):
    pid = await _built(app)
    Script(
        upstream_mock,
        _msg([tool("submit_prd", prd_input(tone="Formal"))]),
        _msg([tool("submit_prd", prd_input(tone="Playful"))]),
    )
    await _turn(app, pid, "make it formal")
    await _turn(app, pid, "no, playful")
    async with app.state.sessionmaker() as s:
        waiting = await waiting_change(s, pid)
    assert waiting is not None and waiting.version == 3
    assert waiting.data["tone"] == "Playful"


async def test_a_built_agent_keeps_its_template(app, upstream_mock):
    pid = await _built(app, template="io")
    script = Script(
        upstream_mock,
        _msg([tool("submit_prd", prd_input(template="chat"))]),
        _msg([text("ok")], "end_turn"),
    )
    await _turn(app, pid, "make it a chat agent")
    result = script.bodies[1]["messages"][-1]["content"][0]
    assert result["is_error"] and result["content"] == TYPE_STAYS
    assert TYPE_STAYS == "To change what kind of agent this is, start a new agent."
    assert len(await _versions(app, pid)) == 1


async def test_a_turn_is_refused_while_a_change_builds(app, upstream_mock, monkeypatch):
    pid = await _built(app)
    monkeypatch.setattr("zerolag.generate.build.build_running", lambda project_id: True)
    script = Script(upstream_mock)
    with pytest.raises(BusyError) as exc:
        await _turn(app, pid, "make it formal")
    assert str(exc.value) == "Zerolag is already building this agent."
    assert script.bodies == []


async def test_an_unbuilt_approved_agent_still_refuses_turns(app, upstream_mock):
    _, pid = await _project(app, status="building")
    script = Script(upstream_mock)
    with pytest.raises(WrongStateError):
        await _turn(app, pid, "change it")
    assert script.bodies == []


async def test_the_prompt_for_a_built_agent_names_its_template(app, upstream_mock):
    pid = await _built(app, template="io")
    script = Script(upstream_mock, _msg([text("ok")], "end_turn"))
    await _turn(app, pid, "make it formal")
    system = script.bodies[0]["system"]
    system = system if isinstance(system, str) else " ".join(b["text"] for b in system)
    assert "Changing a built agent" in system and '"io"' in system


def test_system_prompt_names_the_built_template():
    with_io = system_prompt("caps", built_template="io")
    assert "Changing a built agent" in with_io and '"io"' in with_io
    assert "Changing a built agent" not in system_prompt("caps")
