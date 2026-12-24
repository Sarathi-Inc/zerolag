"""The platform admin's move and tidy routes, and the read-only report command."""

import asyncio

import pytest
from pydantic import SecretStr
from sqlalchemy import select
from test_runtime_deploy import login, settle_all

from agents.legacy_agents import legacy_agent, runs_db
from agents.migrate_helpers import finished
from agents.native_helpers import _close_native, settings  # noqa: F401 (fixtures)
from zerolag.accounts.models import User
from zerolag.agents import migrate
from zerolag.runtime.deploy import NO_SECRET_KEY_MESSAGE

BASE = "/api/admin/agent-moves"


@pytest.fixture(autouse=True)
async def _settled(app):
    yield
    await settle_all(app)


async def _admin(app, a: dict):
    async with app.state.sessionmaker() as db:
        u = await db.scalar(select(User).where(User.id == a["owner"]))
        u.is_admin = True
        await db.commit()
    return a["c"]


async def test_non_admin_gets_403_on_all_three(app, fake_target):
    a = await legacy_agent(app, fake_target, runs_db())
    c = a["c"]
    assert (await c.get(BASE)).status_code == 403
    assert (await c.post(f"{BASE}/move", json={})).status_code == 403
    assert (await c.post(f"{BASE}/tidy", json={})).status_code == 403
    await c.aclose()


async def test_get_shape_with_nothing_pending(app):
    c, owner = await login(app)
    async with app.state.sessionmaker() as db:
        (await db.scalar(select(User).where(User.id == owner))).is_admin = True
        await db.commit()
    r = await c.get(BASE)
    assert r.status_code == 200
    assert r.json() == {"docker": True, "pending": [], "run": None, "moves": [], "move": None}
    await c.aclose()


async def test_post_move_then_get_shows_the_run_and_its_rows(app, fake_target):
    a = await legacy_agent(app, fake_target, runs_db())
    c = await _admin(app, a)
    r = await c.post(f"{BASE}/move", json={})
    assert r.status_code == 202
    run_id = r.json()["runId"]
    await finished(app, run_id)
    body = (await c.get(BASE)).json()
    assert body["pending"] == []
    assert body["run"]["id"] == run_id and body["run"]["kind"] == "move"
    assert body["run"]["status"] == "done" and body["run"]["counts"] == {"moved": 1}
    assert body["run"]["finishedAt"] and body["run"]["startedAt"]
    [m] = body["moves"]
    assert m["projectId"] == a["pid"] and m["group"] == "container"
    assert m["outcome"] == "moved" and m["reason"] is None and m["finishedAt"]
    assert set(m["counts"]) >= {"runs"} and m["name"]
    await c.aclose()


async def test_move_report_stays_after_a_tidy(app, fake_target):
    a = await legacy_agent(app, fake_target, runs_db())
    c = await _admin(app, a)
    move_id = (await c.post(f"{BASE}/move", json={})).json()["runId"]
    await finished(app, move_id)
    tidy_id = (await c.post(f"{BASE}/tidy", json={})).json()["runId"]
    await finished(app, tidy_id)
    body = (await c.get(BASE)).json()
    assert body["run"]["id"] == tidy_id and body["run"]["kind"] == "tidy"
    assert body["move"]["run"]["id"] == move_id and body["move"]["run"]["kind"] == "move"
    [m] = body["move"]["moves"]
    assert m["projectId"] == a["pid"] and m["outcome"] == "moved"
    await c.aclose()


async def test_move_one_agent_and_404_for_one_not_pending(app, fake_target):
    a = await legacy_agent(app, fake_target, runs_db())
    c = await _admin(app, a)
    r = await c.post(f"{BASE}/move", json={"projectId": "prj_nope"})
    assert r.status_code == 404 and r.json()["detail"] == "That agent has nothing to move."
    r = await c.post(f"{BASE}/move", json={"projectId": a["pid"]})
    assert r.status_code == 202
    await finished(app, r.json()["runId"])
    await c.aclose()


async def test_409_while_a_run_is_running(app, fake_target, monkeypatch):
    a = await legacy_agent(app, fake_target, runs_db())
    c = await _admin(app, a)
    go = asyncio.Event()
    real = migrate._move_one

    async def held(*args):
        await go.wait()
        await real(*args)

    monkeypatch.setattr(migrate, "_move_one", held)
    run_id = (await c.post(f"{BASE}/move", json={})).json()["runId"]
    for path in ("move", "tidy"):
        r = await c.post(f"{BASE}/{path}", json={"partial": True})
        assert r.status_code == 409 and r.json()["detail"] == migrate.RUNNING
    go.set()
    await finished(app, run_id)
    await c.aclose()


async def test_tidy_409_while_container_agents_remain_202_with_partial(app, fake_target):
    a = await legacy_agent(app, fake_target, runs_db())
    c = await _admin(app, a)
    r = await c.post(f"{BASE}/tidy", json={})
    assert r.status_code == 409
    assert r.json()["detail"] == "Move every agent first, then tidy."
    r = await c.post(f"{BASE}/tidy", json={"partial": True})
    assert r.status_code == 202
    await finished(app, r.json()["runId"])
    await c.aclose()


async def test_no_docker_refuses_move_and_tidy(app, fake_target):
    a = await legacy_agent(app, fake_target, runs_db())
    c = await _admin(app, a)
    fake_target.reaches_docker = False
    for path in ("move", "tidy"):
        r = await c.post(f"{BASE}/{path}", json={"partial": True})
        assert r.status_code == 409 and r.json()["detail"] == migrate.NO_DOCKER
    assert (await c.get(BASE)).json()["docker"] is False
    for call in (migrate.start_move, migrate.start_tidy):
        with pytest.raises(migrate.NoDocker):
            await call(app, a["owner"])
    assert migrate.NO_DOCKER == (
        "This copy of Zerolag can't reach Docker, so nothing can be moved from here."
    )
    await c.aclose()


async def test_no_secret_key_refuses_move_but_not_tidy(app, fake_target):
    a = await legacy_agent(app, fake_target, runs_db())
    c = await _admin(app, a)
    app.state.settings = app.state.settings.model_copy(update={"zerolag_secret_key": SecretStr("")})
    r = await c.post(f"{BASE}/move", json={})
    assert r.status_code == 409 and r.json()["detail"] == NO_SECRET_KEY_MESSAGE
    with pytest.raises(Exception, match="ZEROLAG_SECRET_KEY"):
        await migrate.start_move(app, a["owner"])
    r = await c.post(f"{BASE}/tidy", json={"partial": True})
    assert r.status_code == 202
    await finished(app, r.json()["runId"])
    await c.aclose()


async def test_migrate_main_exits_1_while_container_agents_remain(app, fake_target, capsys):
    a = await legacy_agent(app, fake_target, runs_db())
    out: list[str] = []
    assert await migrate.report(app.state.sessionmaker, out=out.append) == 1
    assert any("refund-helper" in line for line in out)
    run_id = await migrate.start_move(app, a["owner"])
    await finished(app, run_id)
    out.clear()
    assert await migrate.report(app.state.sessionmaker, out=out.append) == 0
    assert any("moved" in line for line in out)
    await a["c"].aclose()


async def test_move_report_shows_each_agents_latest_move_across_runs(app, fake_target):
    a = await legacy_agent(app, fake_target, runs_db(), slug="first-agent")
    b = await legacy_agent(app, fake_target, runs_db(), slug="second-agent")
    d = await legacy_agent(app, fake_target, None, slug="third-agent")  # history unreadable
    c = await _admin(app, a)
    for pid in (a["pid"], b["pid"]):  # one agent, then another
        r = await c.post(f"{BASE}/move", json={"projectId": pid})
        await finished(app, r.json()["runId"])
    first = (await c.post(f"{BASE}/move", json={})).json()["runId"]  # Move all: d fails
    await finished(app, first)
    last = (await c.post(f"{BASE}/move", json={})).json()["runId"]  # d fails again
    await finished(app, last)
    body = (await c.get(BASE)).json()
    assert body["move"]["run"]["id"] == last
    got = {m["projectId"]: m["outcome"] for m in body["move"]["moves"]}
    assert got == {a["pid"]: "moved", b["pid"]: "moved", d["pid"]: "failed"}
    assert len(body["move"]["moves"]) == 3  # one row per agent: d's latest only
    out: list[str] = []
    await migrate.report(app.state.sessionmaker, out=out.append)
    assert (
        sum("moved:" in line for line in out) == 2 and sum("failed:" in line for line in out) == 1
    )
    for x in (a, b, d):
        await x["c"].aclose()
