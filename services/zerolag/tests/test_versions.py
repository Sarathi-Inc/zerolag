"""Versions: every ready build is a numbered version; the current build; cascades."""

import copy
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
from sqlalchemy import select
from test_generate_build import _login, _project
from test_generate_runner import package
from test_runtime_preview import PW, Upstream, _close_native, agents, settings  # noqa: F401

from zerolag.builder.models import PrdVersion, Project
from zerolag.generate.build import _finish, run_build
from zerolag.generate.models import Build, BuildFile
from zerolag.runtime import agents as runtime_agents
from zerolag.runtime import deploy
from zerolag.versions import store
from zerolag.versions.models import AgentVersion


async def _make_project(app) -> tuple[str, str]:
    async with app.state.sessionmaker() as s:
        from zerolag.accounts.models import User

        u = User(email=f"{uuid4().hex}@x.com", password_hash="x")
        s.add(u)
        await s.flush()
        p = Project(owner_id=u.id, title="t", prompt="p", status="ready")
        s.add(p)
        await s.flush()
        s.add(PrdVersion(project_id=p.id, owner_id=u.id, version=1, data={}))
        s.add(PrdVersion(project_id=p.id, owner_id=u.id, version=2, data={}))
        await s.commit()
        return p.id, u.id


async def _new_build(app, pid: str, oid: str, prd_version: int, status: str = "building") -> str:
    async with app.state.sessionmaker() as s:
        b = Build(project_id=pid, owner_id=oid, prd_version=prd_version, status=status)
        s.add(b)
        await s.commit()
        return b.id


async def _finish_build(app, pid: str, bid: str, status: str, template: bool = False) -> None:
    await _finish(app, pid, bid, None, status, None, template)


async def _versions(app, pid: str) -> list[AgentVersion]:
    async with app.state.sessionmaker() as s:
        rows = await s.scalars(
            select(AgentVersion).where(AgentVersion.project_id == pid).order_by(AgentVersion.number)
        )
        return list(rows)


async def test_ready_build_becomes_next_version(app):
    pid, oid = await _make_project(app)
    b1 = await _new_build(app, pid, oid, 1)
    await _finish_build(app, pid, b1, "ready")
    b2 = await _new_build(app, pid, oid, 2)
    await _finish_build(app, pid, b2, "ready")
    vs = await _versions(app, pid)
    assert [(v.number, v.build_id, v.kind) for v in vs] == [(1, b1, "plan"), (2, b2, "plan")]
    assert vs[0].id.startswith("ver_")
    async with app.state.sessionmaker() as s:
        changes = await store.list_changes(s, pid)
    assert [(c.kind, c.version_number, c.summary) for c in changes] == [
        ("version", 2, "Built from plan version 2."),
        ("version", 1, "Built from plan version 1."),
    ]
    assert changes[0].id.startswith("chg_")


async def test_template_rebuild_summary(app):
    pid, oid = await _make_project(app)
    b1 = await _new_build(app, pid, oid, 1)
    await _finish_build(app, pid, b1, "ready", template=True)
    (v,) = await _versions(app, pid)
    assert (v.kind, v.summary) == ("template", "Rebuilt on the latest template.")
    async with app.state.sessionmaker() as s:
        (c,) = await store.list_changes(s, pid)
    assert c.summary == "Rebuilt on the latest template."


async def test_failed_build_is_not_a_version(app):
    pid, oid = await _make_project(app)
    b1 = await _new_build(app, pid, oid, 1)
    await _finish_build(app, pid, b1, "build_failed")
    assert await _versions(app, pid) == []
    async with app.state.sessionmaker() as s:
        assert await store.list_changes(s, pid) == []
        assert await store.current_build(s, pid) is None
        assert await store.current_version(s, pid) is None


async def test_current_build_prefers_pin(app):
    pid, oid = await _make_project(app)
    b1 = await _new_build(app, pid, oid, 1)
    await _finish_build(app, pid, b1, "ready")
    b2 = await _new_build(app, pid, oid, 2)
    await _finish_build(app, pid, b2, "ready")
    v1, _v2 = await _versions(app, pid)
    async with app.state.sessionmaker() as s:
        assert (await store.current_build(s, pid)).id == b2
        (await s.get(Project, pid)).current_version_id = v1.id
        await s.commit()
        assert (await store.current_build(s, pid)).id == b1
        assert (await store.current_version(s, pid)).number == 1
    b3 = await _new_build(app, pid, oid, 2)
    await _finish_build(app, pid, b3, "ready")
    async with app.state.sessionmaker() as s:
        assert (await s.get(Project, pid)).current_version_id is None
        assert (await store.current_build(s, pid)).id == b3
        assert (await store.current_version(s, pid)).number == 3
        assert (await runtime_agents.current_build(s, pid)).id == b3


async def test_record_change_and_order(app):
    pid, oid = await _make_project(app)
    async with app.state.sessionmaker() as s:
        await store.record_change(s, pid, oid, "revert", "Reverted to v1.", version_number=1)
        await store.record_change(s, pid, oid, "case_added", "Added a saved test case.")
        await s.commit()
        changes = await store.list_changes(s, pid)
    assert [c.kind for c in changes] == ["case_added", "revert"]
    assert changes[1].version_number == 1 and changes[0].version_number is None


async def test_run_build_with_slots_is_a_template_version(app, monkeypatch):
    """The real run_build path: `slots` marks a template rebuild."""
    from zerolag.generate import build as build_module

    async def fake_rebuild(app, state, slots):
        return None

    monkeypatch.setattr(build_module, "_rebuild", fake_rebuild)
    _c, owner = await _login(app)
    pid = await _project(app, owner, status="approved")
    async with app.state.sessionmaker() as s:
        b = Build(project_id=pid, owner_id=owner, prd_version=1)
        s.add(b)
        await s.commit()
        bid = b.id
    await run_build(app, pid, bid, {"prompt.md": "x"})
    (v,) = await _versions(app, pid)
    assert (v.build_id, v.kind) == (bid, "template")


async def test_project_delete_cascades(app):
    pid, oid = await _make_project(app)
    b1 = await _new_build(app, pid, oid, 1)
    await _finish_build(app, pid, b1, "ready")
    (v1,) = await _versions(app, pid)
    async with app.state.sessionmaker() as s:
        (await s.get(Project, pid)).current_version_id = v1.id
        await s.commit()
    async with app.state.sessionmaker() as s:
        await s.delete(await s.get(Project, pid))
        await s.commit()
    assert await _versions(app, pid) == []
    async with app.state.sessionmaker() as s:
        assert await store.list_changes(s, pid) == []


async def test_deleting_a_version_unpins_it(app):
    pid, oid = await _make_project(app)
    b1 = await _new_build(app, pid, oid, 1)
    await _finish_build(app, pid, b1, "ready")
    (v1,) = await _versions(app, pid)
    async with app.state.sessionmaker() as s:
        (await s.get(Project, pid)).current_version_id = v1.id
        await s.commit()
    async with app.state.sessionmaker() as s:
        await s.delete(await s.get(AgentVersion, v1.id))
        await s.commit()
        assert (await s.get(Project, pid)).current_version_id is None


async def _two_versions_with_files(app, owner: str) -> tuple[str, str, str, list[AgentVersion]]:
    files, _ = package()
    async with app.state.sessionmaker() as s:
        p = Project(owner_id=owner, title="Refund", prompt="p", status="ready")
        s.add(p)
        await s.flush()
        data = PrdVersion  # noqa: F841
        from test_runtime_preview import PRD as RPRD
        from test_runtime_preview import PrdView

        pd = PrdView.model_validate(copy.deepcopy(RPRD)).model_dump(by_alias=True, mode="json")
        s.add(PrdVersion(project_id=p.id, owner_id=owner, version=1, data=pd))
        ids = []
        for i in range(2):
            b = Build(
                project_id=p.id,
                owner_id=owner,
                prd_version=1,
                status="building",
                created_at=datetime.now(UTC) + timedelta(seconds=i),
            )
            s.add(b)
            await s.flush()
            s.add_all(BuildFile(build_id=b.id, path=k, content=v) for k, v in files.items())
            ids.append(b.id)
        await s.commit()
        pid = p.id
    for bid in ids:
        await _finish_build(app, pid, bid, "ready")
    return pid, ids[0], ids[1], await _versions(app, pid)


async def test_deploy_and_preview_use_current_build(app, upstream_mock, fake_target, agents):  # noqa: F811
    c = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
    r = await c.post("/api/auth/signup", json={"email": f"{uuid4().hex}@x.com", "password": PW})
    assert r.status_code == 201
    owner = (await c.get("/api/auth/me")).json()["id"]
    pid, b1, b2, (v1, _v2) = await _two_versions_with_files(app, owner)
    async with app.state.sessionmaker() as s:
        project = await s.get(Project, pid)
        assert (await deploy._build_to_deploy(s, project, False)).id == b2
        project.current_version_id = v1.id
        await s.commit()
        assert (await deploy._build_to_deploy(s, project, False)).id == b1
    r = await c.post(f"/api/projects/{pid}/preview", json={})
    assert r.status_code == 200, r.text
    assert app.state.previews[(pid, owner)].build_id == b1
    assert fake_target.containers == {}  # a chat agent's session runs inside Zerolag


async def test_package_download_uses_the_current_version(app):
    import io
    import zipfile

    c = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
    r = await c.post("/api/auth/signup", json={"email": f"{uuid4().hex}@x.com", "password": PW})
    assert r.status_code == 201
    owner = (await c.get("/api/auth/me")).json()["id"]
    pid, b1, _b2, (v1, _v2) = await _two_versions_with_files(app, owner)
    async with app.state.sessionmaker() as s:
        s.add(BuildFile(build_id=b1, path="ONLY_IN_V1.txt", content="v1"))
        (await s.get(Project, pid)).current_version_id = v1.id
        await s.commit()
    names = zipfile.ZipFile(io.BytesIO((await c.get(f"/api/projects/{pid}/package.zip")).content))
    assert any(n.endswith("/ONLY_IN_V1.txt") for n in names.namelist())
    async with app.state.sessionmaker() as s:
        (await s.get(Project, pid)).current_version_id = None
        await s.commit()
    names = zipfile.ZipFile(io.BytesIO((await c.get(f"/api/projects/{pid}/package.zip")).content))
    assert not any(n.endswith("/ONLY_IN_V1.txt") for n in names.namelist())
    await c.aclose()
