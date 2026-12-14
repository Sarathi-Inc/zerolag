"""Level 8: an agent's self-improvement setting and standing (GET/PUT /autonomy)."""

import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import select, update
from test_generate_build import _login, _project

from zerolag.autonomy import pools
from zerolag.autonomy.models import AgentAutonomy
from zerolag.builder.models import PrdVersion
from zerolag.generate.models import Build
from zerolag.versions import cases as saved
from zerolag.versions import runs
from zerolag.versions import store as versions_store

NEEDED = {"cleanReleases": 3, "anchors": 3, "core": 3, "hidden": 5}


@pytest.fixture(autouse=True)
def _key(app):
    app.state.settings = app.state.settings.model_copy(
        update={"zerolag_secret_key": SecretStr(Fernet.generate_key().decode())}
    )


@pytest.fixture
def started(monkeypatch) -> list[str]:
    """Generation is faked: each start is recorded and frees the slot."""
    calls: list[str] = []

    def fake_start(app, project_id, owner_id):
        calls.append(project_id)
        runs.release(project_id)

    monkeypatch.setattr(pools, "start", fake_start)
    return calls


async def _agent(app, *, template: str = "chat", version: bool = True):
    c, oid = await _login(app)
    pid = await _project(app, oid, status="ready")
    if template != "chat":  # stored as is: a task plan needs settings this test doesn't use
        async with app.state.sessionmaker() as s:
            row = await s.scalar(select(PrdVersion).where(PrdVersion.project_id == pid))
            row.data = {**row.data, "template": template}
            await s.commit()
    if version:
        async with app.state.sessionmaker() as s:
            b = Build(project_id=pid, owner_id=oid, prd_version=1, status="ready")
            s.add(b)
            await s.flush()
            await versions_store.add_version(s, b, "plan", app.state.settings, copy_cases=False)
            await s.commit()
    return c, oid, pid


async def test_defaults_on_first_read(app):
    c, _oid, pid = await _agent(app)
    r = await c.get(f"/api/projects/{pid}/autonomy")
    assert r.status_code == 200
    assert r.json() == {
        "mode": "earned",
        "standing": "suggest",
        "cleanReleases": 0,
        "needed": NEEDED,
        "have": {"anchors": 0, "core": 0, "hidden": 0},
        "poolsStatus": "none",
        "poolsError": None,
        "coreTests": [],
        "available": True,
        "pausedAfterRollbacks": False,
        "watch": None,
        "automaticToday": 0,
    }
    async with app.state.sessionmaker() as s:
        assert await s.get(AgentAutonomy, pid) is not None  # committed before the response


async def test_put_each_mode(app, started):
    c, _oid, pid = await _agent(app)
    for mode in ("suggest", "off", "earned"):
        r = await c.put(f"/api/projects/{pid}/autonomy", json={"mode": mode})
        assert r.status_code == 200, r.text
        assert r.json()["mode"] == mode and r.json()["standing"] == "suggest"
    assert (await c.get(f"/api/projects/{pid}/autonomy")).json()["mode"] == "earned"


async def test_off_keeps_standing(app, started):
    c, _oid, pid = await _agent(app)
    await c.get(f"/api/projects/{pid}/autonomy")
    async with app.state.sessionmaker() as s:
        await s.execute(
            update(AgentAutonomy)
            .where(AgentAutonomy.project_id == pid)
            .values(standing="automatic", clean_releases=4)
        )
        await s.commit()
    body = (await c.put(f"/api/projects/{pid}/autonomy", json={"mode": "off"})).json()
    assert (body["mode"], body["standing"], body["cleanReleases"]) == ("off", "automatic", 4)


async def test_put_starts_generation_once(app, started):
    c, _oid, pid = await _agent(app)
    r = await c.put(f"/api/projects/{pid}/autonomy", json={"mode": "suggest"})
    assert r.json()["poolsStatus"] == "generating"
    assert started == [pid]
    r = await c.put(f"/api/projects/{pid}/autonomy", json={"mode": "earned"})
    assert started == [pid]


async def test_off_never_starts_generation(app, started):
    c, _oid, pid = await _agent(app)
    r = await c.put(f"/api/projects/{pid}/autonomy", json={"mode": "off"})
    assert r.json()["poolsStatus"] == "none" and started == []


async def test_put_while_busy_leaves_pools_for_later(app, started):
    c, _oid, pid = await _agent(app)
    assert runs.reserve(pid)
    try:
        r = await c.put(f"/api/projects/{pid}/autonomy", json={"mode": "earned"})
    finally:
        runs.release(pid)
    assert r.status_code == 200 and r.json()["poolsStatus"] == "none" and started == []


async def test_task_agent_is_not_available(app):
    c, _oid, pid = await _agent(app, template="task", version=False)
    body = (await c.get(f"/api/projects/{pid}/autonomy")).json()
    assert body["available"] is False
    r = await c.put(f"/api/projects/{pid}/autonomy", json={"mode": "earned"})
    assert (r.status_code, r.json()["detail"]) == (
        409,
        "Long-running agents don't improve themselves yet.",
    )


async def test_another_owners_project_is_404(app):
    _c, _oid, pid = await _agent(app)
    other, _ = await _login(app)
    assert (await other.get(f"/api/projects/{pid}/autonomy")).status_code == 404
    r = await other.put(f"/api/projects/{pid}/autonomy", json={"mode": "off"})
    assert r.status_code == 404


async def test_standing_cant_be_set(app):
    c, _oid, pid = await _agent(app)
    r = await c.put(
        f"/api/projects/{pid}/autonomy", json={"mode": "earned", "standing": "automatic"}
    )
    assert r.status_code == 422
    r = await c.put(f"/api/projects/{pid}/autonomy", json={"mode": "always"})
    assert r.status_code == 422
    r = await c.put(f"/api/projects/{pid}/autonomy", json={})
    assert r.status_code == 422


async def test_core_tests_show_inputs_only_and_counts(app):
    c, oid, pid = await _agent(app)
    convo = [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "hello"},
        {"role": "user", "content": "Where is\n my order?"},
    ]
    judge = [{"kind": "judge", "rubric": "secret rubric"}]
    async with app.state.sessionmaker() as s:
        st = app.state.settings
        core1 = await saved.add_case(
            s,
            st,
            pid,
            oid,
            "generated",
            {"example": 0, "input": "Refund?", "checks": judge},
            "core",
        )
        core2 = await saved.add_case(
            s, st, pid, oid, "generated", {"example": 0, "input": convo, "checks": judge}, "core"
        )
        await saved.add_case(
            s, st, pid, oid, "generated", {"example": 0, "input": "x", "checks": judge}, "hidden"
        )
        await s.commit()
        ids = [core1.id, core2.id]
    body = (await c.get(f"/api/projects/{pid}/autonomy")).json()
    assert body["coreTests"] == [
        {"id": ids[0], "input": "Refund?"},
        {"id": ids[1], "input": "Where is my order?"},
    ]
    assert body["have"] == {"anchors": 0, "core": 2, "hidden": 1}
    assert "secret rubric" not in str(body)


async def test_interrupted_generation_reads_as_failed(app):
    c, oid, pid = await _agent(app)
    async with app.state.sessionmaker() as s:
        await s.merge(AgentAutonomy(project_id=pid, owner_id=oid, pools_status="generating"))
        await s.commit()
    body = (await c.get(f"/api/projects/{pid}/autonomy")).json()
    assert (body["poolsStatus"], body["poolsError"]) == ("failed", pools.INTERRUPTED)
