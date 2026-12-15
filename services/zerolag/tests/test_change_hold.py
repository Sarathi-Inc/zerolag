"""Task 4: no surprise go-live from Level 8. While a plan change waits for the owner to redeploy
it, the agent's own improvements don't start and an automatic release asks first."""

import pytest
from sqlalchemy import select
from test_improve_api import FIXED
from test_improve_run import FakeRuns, _key, _setup  # noqa: F401  (fixture)

from zerolag.autonomy import decide
from zerolag.improve import run as improve_run
from zerolag.improve import start as improve_start
from zerolag.improve.models import Improvement
from zerolag.runtime.models import AgentRuntime
from zerolag.versions import store as versions_store
from zerolag.versions.models import AgentVersion


@pytest.fixture(autouse=True)
def _no_background_run(monkeypatch):
    monkeypatch.setattr(improve_run, "start", lambda app, row_id, project_id: None)


async def _agent(app, monkeypatch, *, held: bool):
    """A built agent with saved cases; `held` deploys its first build while the second is current."""
    fr = FakeRuns(*FIXED)
    _c, oid, pid, _v2, _fb, _judge = await _setup(app, monkeypatch, fr)
    if held:
        async with app.state.sessionmaker() as s:
            v1 = await s.scalar(
                select(AgentVersion).where(AgentVersion.project_id == pid, AgentVersion.number == 1)
            )
            s.add(
                AgentRuntime(
                    project_id=pid,
                    owner_id=oid,
                    deployed_status="running",
                    deployed_build_id=v1.build_id,
                )
            )
            await s.commit()
    return pid


async def test_an_automatic_trigger_is_refused_while_a_change_waits_for_deploy(app, monkeypatch):
    pid = await _agent(app, monkeypatch, held=True)
    with pytest.raises(improve_start.Refused) as e:
        await improve_start.start(app, pid, "fixes")
    assert e.value.sentence == improve_start.HELD


async def test_the_owner_can_still_start_an_improvement_while_held(app, monkeypatch):
    pid = await _agent(app, monkeypatch, held=True)
    row = await improve_start.start(app, pid, "owner")
    assert row.status == "running"


async def test_an_automatic_release_asks_while_held(app, monkeypatch):
    pid = await _agent(app, monkeypatch, held=True)
    async with app.state.sessionmaker() as s:
        row = Improvement(id="imp_x", project_id=pid, owner_id="o", trigger="fixes")
        assert await decide.ask_reason(s, row, None) == decide.UNDEPLOYED_CHANGE


async def test_not_held_agents_behave_as_before(app, monkeypatch):
    pid = await _agent(app, monkeypatch, held=False)
    row = await improve_start.start(app, pid, "weekly")
    assert row.status == "running"
    async with app.state.sessionmaker() as s:
        base = await versions_store.current_version(s, pid)
        row = Improvement(
            id="imp_x", project_id=pid, owner_id="o", trigger="fixes", base_version_id=base.id
        )
        assert await decide.ask_reason(s, row, None) is None
