from datetime import UTC, datetime

import httpx
from sqlalchemy import select

from zerolag.accounts.models import User
from zerolag.builder.models import PrdVersion, Project
from zerolag.generate.models import Build

PW = "correct horse battery"


async def _signup(app, email: str) -> tuple[httpx.AsyncClient, str]:
    c = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
    assert (
        await c.post("/api/auth/signup", json={"email": email, "password": PW})
    ).status_code == 201
    async with app.state.sessionmaker() as s:
        return c, await s.scalar(select(User.id).where(User.email == email))


async def test_versions_newest_first_with_build_summaries(app):
    c, uid = await _signup(app, "a@example.com")
    t = datetime(2026, 11, 28, 10, 0, tzinfo=UTC)
    async with app.state.sessionmaker() as s:
        p = Project(owner_id=uid, title="Bot", prompt="x", status="ready")
        s.add(p)
        await s.flush()
        for v, changed, approved in ((1, [], t), (2, ["goal"], None), (3, ["modelTier"], t)):
            s.add(
                PrdVersion(
                    project_id=p.id,
                    owner_id=uid,
                    version=v,
                    data={"version": v, "changed": changed},
                    approved_at=approved,
                )
            )
        cases = [
            {"index": 0, "passed": True},
            {"index": 1, "passed": False},
            {"index": 2, "passed": True},
        ]
        s.add(
            Build(
                project_id=p.id,
                owner_id=uid,
                prd_version=1,
                status="build_failed",
                cases=cases[:1],
                finished_at=t,
            )
        )
        s.add(
            Build(
                project_id=p.id,
                owner_id=uid,
                prd_version=3,
                status="ready",
                cases=cases,
                finished_at=t,
            )
        )
        await s.commit()
        pid = p.id
    r = await c.get(f"/api/projects/{pid}/versions")
    assert r.status_code == 200
    vs = r.json()
    assert [v["version"] for v in vs] == [3, 2, 1]
    assert vs[0]["changed"] == ["modelTier"] and vs[0]["approvedAt"] is not None
    assert vs[0]["build"] == {
        "status": "ready",
        "finishedAt": "2026-11-28T10:00:00Z",
        "casesPassed": 2,
        "casesTotal": 3,
    }
    assert vs[1]["build"] is None and vs[1]["approvedAt"] is None
    assert vs[2]["build"]["status"] == "build_failed" and vs[2]["build"]["casesTotal"] == 1
    assert vs[2]["createdAt"].endswith("Z")


async def test_versions_of_another_users_project_is_404(app):
    a, uid = await _signup(app, "a@example.com")
    b, _ = await _signup(app, "b@example.com")
    async with app.state.sessionmaker() as s:
        p = Project(owner_id=uid, title="Bot", prompt="x")
        s.add(p)
        await s.commit()
        pid = p.id
    assert (await b.get(f"/api/projects/{pid}/versions")).status_code == 404
    assert (await a.get(f"/api/projects/{pid}/versions")).json() == []


async def test_versions_use_the_newest_build_of_each_version(app):
    c, uid = await _signup(app, "newest@example.com")
    t = datetime(2026, 11, 28, 10, 0, tzinfo=UTC)
    async with app.state.sessionmaker() as s:
        p = Project(owner_id=uid, title="Bot", prompt="x", status="ready")
        s.add(p)
        await s.flush()
        s.add(PrdVersion(project_id=p.id, owner_id=uid, version=1, data={"version": 1}))
        for i, (status, cases) in enumerate(
            (("build_failed", [{"passed": False}]), ("ready", [{"passed": True}, {"passed": True}]))
        ):
            s.add(
                Build(
                    project_id=p.id,
                    owner_id=uid,
                    prd_version=1,
                    status=status,
                    cases=cases,
                    created_at=t.replace(minute=i),
                )
            )
        await s.commit()
        pid = p.id
    (v,) = (await c.get(f"/api/projects/{pid}/versions")).json()
    assert v["build"]["status"] == "ready"
    assert (v["build"]["casesPassed"], v["build"]["casesTotal"]) == (2, 2)
