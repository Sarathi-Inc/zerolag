"""The Changes list and one-click revert."""

import httpx
from sqlalchemy import select
from test_generate_build import _login, _project
from test_runtime_preview import Upstream, agents  # noqa: F401
from test_versions import _finish_build, _new_build

from zerolag.builder.models import Project
from zerolag.generate import build as build_mod
from zerolag.generate.models import Build
from zerolag.runtime import deploy, preview
from zerolag.runtime.models import AgentRuntime
from zerolag.versions import store
from zerolag.versions.models import AgentVersion


async def _two_versions(app) -> tuple[httpx.AsyncClient, str, str, list[str]]:
    c, oid = await _login(app)
    pid = await _project(app, oid, status="ready")
    ids = []
    for passed in ([True, True], [True, False, False]):
        bid = await _new_build(app, pid, oid, 1)
        async with app.state.sessionmaker() as s:
            (await s.get(Build, bid)).cases = [{"name": "c", "passed": p} for p in passed]
            await s.commit()
        await _finish_build(app, pid, bid, "ready")
        ids.append(bid)
    return c, pid, oid, ids


async def _project_row(app, pid: str) -> Project:
    async with app.state.sessionmaker() as s:
        return await s.get(Project, pid)


async def test_list_shape_and_order(app):
    c, pid, _oid, _ids = await _two_versions(app)
    r = await c.get(f"/api/projects/{pid}/changes")
    assert r.status_code == 200
    body = r.json()
    assert body["current"] == 2
    assert body["live"] is None
    v2, v1 = body["versions"]
    assert (v2["number"], v2["kind"], v2["summary"], v2["planVersion"]) == (
        2,
        "plan",
        "Built from plan version 1.",
        1,
    )
    assert (v2["casesPassed"], v2["casesTotal"]) == (1, 3)
    assert (v1["number"], v1["casesPassed"], v1["casesTotal"]) == (1, 2, 2)
    assert "createdAt" in v2
    assert [(ch["kind"], ch["versionNumber"]) for ch in body["changes"]] == [
        ("version", 2),
        ("version", 1),
    ]
    assert set(body["changes"][0]) == {
        "id",
        "kind",
        "summary",
        "versionNumber",
        "createdAt",
        "actor",
        "actorEmail",
        "reason",
    }
    assert (body["changes"][0]["actor"], body["changes"][0]["reason"]) == ("owner", None)


async def test_revert_undeployed_pins_stops_preview_and_records(app, monkeypatch):
    c, pid, _oid, _ids = await _two_versions(app)
    stopped: list[str] = []

    async def fake_stop(_app, project_id, expected=None):
        stopped.append(project_id)

    monkeypatch.setattr(preview, "stop_preview", fake_stop)
    r = await c.post(f"/api/projects/{pid}/changes/revert", json={"version": 1})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["current"] == 1
    assert body["changes"][0]["kind"] == "revert"
    assert body["changes"][0]["summary"] == "Reverted to v1."
    assert body["changes"][0]["versionNumber"] == 1
    assert stopped == [pid]
    async with app.state.sessionmaker() as s:
        assert (await store.current_version(s, pid)).number == 1
    again = (await c.get(f"/api/projects/{pid}/changes")).json()
    assert again["current"] == 1


async def test_revert_deployed_redeploys_that_build(app, monkeypatch):
    c, pid, _oid, ids = await _two_versions(app)
    async with app.state.sessionmaker() as s:
        s.add(AgentRuntime(project_id=pid, owner_id=(await s.get(Project, pid)).owner_id))
        await s.commit()
        rt = await s.scalar(select(AgentRuntime).where(AgentRuntime.project_id == pid))
        rt.deployed_status = "running"
        rt.deployed_build_id = ids[1]
        rt.slug = "x"
        await s.commit()
    calls: list[dict] = []

    async def fake_start(app_, project_id, rotate_key, rotate_secret=False, build_id=None):
        calls.append({"project": project_id, "build_id": build_id})
        async with app_.state.sessionmaker() as s:
            return await s.scalar(select(AgentRuntime)), None, None

    monkeypatch.setattr(deploy, "_start_deploy", fake_start)
    r = await c.post(f"/api/projects/{pid}/changes/revert", json={"version": 1})
    assert r.status_code == 200, r.text
    assert calls == [{"project": pid, "build_id": ids[0]}]
    assert r.json()["current"] == 1
    assert r.json()["changes"][0]["summary"] == "Reverted to v1."


async def test_revert_errors(app):
    c, pid, _oid, _ids = await _two_versions(app)
    url = f"/api/projects/{pid}/changes/revert"
    r = await c.post(url, json={"version": 9})
    assert (r.status_code, r.json()["detail"]) == (404, "No version 9 for this agent.")
    r = await c.post(url, json={"version": 2})
    assert (r.status_code, r.json()["detail"]) == (409, "v2 is already the current version.")
    assert (await c.post(url, json={"version": 0})).status_code == 422
    await c.post(url, json={"version": 1})
    r = await c.post(url, json={"version": 1})
    assert (r.status_code, r.json()["detail"]) == (409, "v1 is already the current version.")


async def test_revert_during_a_build_is_refused(app):
    c, pid, _oid, _ids = await _two_versions(app)
    build_mod._running.add(pid)
    try:
        r = await c.post(f"/api/projects/{pid}/changes/revert", json={"version": 1})
    finally:
        build_mod._running.discard(pid)
    assert (r.status_code, r.json()["detail"]) == (409, build_mod.BUILDING_MESSAGE)
    assert (await c.get(f"/api/projects/{pid}/changes")).json()["current"] == 2


async def test_revert_during_a_deploy_is_refused(app):
    c, pid, _oid, _ids = await _two_versions(app)
    import asyncio

    task = asyncio.create_task(asyncio.sleep(30))
    app.state.deploys[pid] = task
    try:
        r = await c.post(f"/api/projects/{pid}/changes/revert", json={"version": 1})
    finally:
        app.state.deploys.pop(pid, None)
        task.cancel()
    assert (r.status_code, r.json()["detail"]) == (409, deploy.BUSY_MESSAGE)


async def test_new_build_after_revert_is_current(app):
    c, pid, oid, _ids = await _two_versions(app)
    await c.post(f"/api/projects/{pid}/changes/revert", json={"version": 1})
    bid = await _new_build(app, pid, oid, 1)
    await _finish_build(app, pid, bid, "ready")
    body = (await c.get(f"/api/projects/{pid}/changes")).json()
    assert body["current"] == 3
    assert [(ch["kind"], ch["versionNumber"]) for ch in body["changes"]] == [
        ("version", 3),
        ("revert", 1),
        ("version", 2),
        ("version", 1),
    ]


async def test_another_owner_gets_404(app):
    _c, pid, _oid, _ids = await _two_versions(app)
    other, _ = await _login(app)
    assert (await other.get(f"/api/projects/{pid}/changes")).status_code == 404
    r = await other.post(f"/api/projects/{pid}/changes/revert", json={"version": 1})
    assert r.status_code == 404


async def test_deployment_reports_its_version(app):
    c, pid, _oid, ids = await _two_versions(app)
    assert (await c.get(f"/api/projects/{pid}/deployment")).json()["version"] is None
    async with app.state.sessionmaker() as s:
        s.add(AgentRuntime(project_id=pid, owner_id=(await s.get(Project, pid)).owner_id))
        await s.commit()
        rt = await s.scalar(select(AgentRuntime).where(AgentRuntime.project_id == pid))
        rt.deployed_status = "running"
        rt.deployed_build_id = ids[0]
        await s.commit()
    r = await c.get(f"/api/projects/{pid}/deployment")
    assert r.json()["version"] == 1
    body = (await c.get(f"/api/projects/{pid}/changes")).json()
    assert body["live"] == 1


async def test_pin_must_belong_to_the_project(app):
    _c, pid, _oid, _ids = await _two_versions(app)
    _c2, pid2, _o2, _ = await _two_versions(app)
    async with app.state.sessionmaker() as s:
        foreign = await s.scalar(
            select(AgentVersion).where(AgentVersion.project_id == pid2, AgentVersion.number == 1)
        )
        (await s.get(Project, pid)).current_version_id = foreign.id
        await s.commit()
    async with app.state.sessionmaker() as s:
        assert (await store.current_version(s, pid)).project_id == pid
