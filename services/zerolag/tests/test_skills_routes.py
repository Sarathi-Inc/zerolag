"""The owner's skills API: create, edit, upload, import from GitHub, Delegate switches."""

import io
import tarfile
import zipfile

import httpx
from sqlalchemy import select

from zerolag.builder.models import PrdVersion, Project
from zerolag.skills import library
from zerolag.skills.format import ParsedSkill
from zerolag.skills.models import Skill

PW = "correct-horse-battery"
SKILL_MD = "---\nname: {name}\ndescription: {desc}\nlicense: MIT\n---\n{body}\n"


def _md(name="lead-follow-up", desc="Follow up on leads", body="Write the follow-up."):
    return SKILL_MD.format(name=name, desc=desc, body=body)


async def _signup(app, email) -> httpx.AsyncClient:
    c = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
    assert (
        await c.post("/api/auth/signup", json={"email": email, "password": PW})
    ).status_code == 201
    return c


def _tarball(files: dict[str, bytes], top="repo-main") -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for path, data in files.items():
            info = tarfile.TarInfo(f"{top}/{path}")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


class _NetworkStream(httpx.AsyncByteStream):
    """A body not yet read, as from a real socket (public_get reads raw bytes itself)."""

    def __init__(self, data: bytes):
        self.data = data

    async def __aiter__(self):
        yield self.data


def _stub_github(app, archive: bytes | None, status=200, seen: list | None = None):
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(f"https://{request.headers['host']}{request.url.path}")
        return httpx.Response(
            status,
            headers={"content-type": "application/x-gzip"},
            stream=_NetworkStream(archive or b""),
        )

    app.state.tools_resolver = lambda host: ["140.82.112.10"]
    app.state.skills_http = lambda: httpx.AsyncClient(
        transport=httpx.MockTransport(handler), trust_env=False
    )


async def _names(app, owner_email_client) -> list[str]:
    return [s["name"] for s in (await owner_email_client.get("/api/skills")).json()]


async def _create(c, name="lead-follow-up", body="v1", files=None):
    return await c.post(
        "/api/skills",
        json={
            "name": name,
            "description": "Follow up on leads",
            "body": body,
            "files": files or {},
        },
    )


async def test_create_edit_versions(app):
    c = await _signup(app, "a@x.io")
    try:
        r = await _create(c, files={"notes.md": "n1"})
        assert r.status_code == 201 and r.json() == {"name": "lead-follow-up", "version": 1}
        assert (await _create(c)).status_code == 422  # name taken
        r = await c.put(
            "/api/skills/lead-follow-up",
            json={"description": "New d", "body": "v2", "files": {"notes.md": "n2"}},
        )
        assert r.status_code == 200 and r.json()["version"] == 2
        d = (await c.get("/api/skills/lead-follow-up")).json()
        assert (d["version"], d["body"], d["files"], d["description"]) == (
            2,
            "v2",
            {"notes.md": "n2"},
            "New d",
        )
        assert [(v["version"], v["author"]) for v in d["versions"]] == [(2, "owner"), (1, "owner")]
        assert d["used_by"] == [] and d["source"] == "yours"
        row = next(s for s in (await c.get("/api/skills")).json() if s["name"] == "lead-follow-up")
        assert row["version"] == 2 and row["used_by"] == 0 and row["delegate_enabled"] is True
        assert row["pending_token_version"] is None
        bad = await c.post(
            "/api/skills", json={"name": "Bad Name", "description": "d", "body": "b", "files": {}}
        )
        assert bad.status_code == 422 and "lowercase" in bad.json()["detail"]
        exe = await _create(c, name="other", files={"run.sh": "x"})
        assert exe.status_code == 422 and "run.sh" in exe.json()["detail"]
    finally:
        await c.aclose()


async def test_upload_zip(app):
    c = await _signup(app, "a@x.io")
    try:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("my-skill/SKILL.md", _md(name="zipped"))
            z.writestr("my-skill/ref/guide.md", "guide")
            z.writestr("__MACOSX/my-skill/._SKILL.md", "junk")
            z.writestr("my-skill/.DS_Store", "junk")
        r = await c.post("/api/skills/upload", files={"file": ("my-skill.zip", buf.getvalue())})
        assert r.status_code == 201, r.text
        d = (await c.get("/api/skills/zipped")).json()
        assert d["files"] == {"ref/guide.md": "guide"} and d["license"] == "MIT"
        # a bare SKILL.md works too
        r = await c.post(
            "/api/skills/upload", files={"file": ("SKILL.md", _md(name="bare").encode())}
        )
        assert r.status_code == 201 and r.json()["name"] == "bare"
        r = await c.post("/api/skills/upload", files={"file": ("x.zip", b"not a zip")})
        assert r.status_code == 422
        r = await c.post("/api/skills/upload", files={"file": ("SKILL.md", b"no frontmatter")})
        assert r.status_code == 422 and "SKILL.md needs" in r.json()["detail"]
    finally:
        await c.aclose()


async def test_import_preview_saves_nothing(app):
    c = await _signup(app, "a@x.io")
    try:
        seen: list[str] = []
        _stub_github(
            app,
            _tarball({"skills/pdf/SKILL.md": _md(name="pdf").encode(), "README.md": b"r"}),
            seen=seen,
        )
        url = "https://github.com/acme/skills/tree/main/skills/pdf"
        r = await c.post("/api/skills/import/preview", json={"url": url})
        assert r.status_code == 200, r.text
        p = r.json()
        assert (p["name"], p["license"], p["exists"]) == ("pdf", "MIT", False)
        assert seen == ["https://codeload.github.com/acme/skills/tar.gz/main"]
        assert await _names(app, c) == []
    finally:
        await c.aclose()


async def test_import_records_source_and_license(app):
    c = await _signup(app, "a@x.io")
    try:
        _stub_github(
            app,
            _tarball({"skills/pdf/SKILL.md": _md(name="pdf").encode(), "skills/pdf/ref.md": b"r"}),
        )
        url = "https://github.com/acme/skills/tree/main/skills/pdf"
        r = await c.post("/api/skills/import", json={"url": url})
        assert r.status_code == 201 and r.json() == {"name": "pdf", "version": 1, "license": "MIT"}
        d = (await c.get("/api/skills/pdf")).json()
        assert (d["source"], d["source_url"], d["license"], d["files"]) == (
            "imported",
            url,
            "MIT",
            {"ref.md": "r"},
        )
        # unchanged, then changed upstream
        r = await c.post("/api/skills/pdf/check-update", json={})
        assert r.status_code == 200 and r.json()["changed"] is False
        _stub_github(
            app,
            _tarball(
                {
                    "skills/pdf/SKILL.md": _md(name="pdf", body="New").encode(),
                    "skills/pdf/ref.md": b"r",
                }
            ),
        )
        r = await c.post("/api/skills/pdf/check-update", json={})
        assert r.json()["changed"] is True and r.json()["body"] == "New"
        assert (await c.get("/api/skills/pdf")).json()["version"] == 1  # a check saves nothing
        # a repo root works (ref HEAD)
        seen: list[str] = []
        _stub_github(app, _tarball({"SKILL.md": _md(name="root-skill").encode()}), seen=seen)
        r = await c.post("/api/skills/import", json={"url": "https://github.com/acme/one"})
        assert r.status_code == 201 and seen == ["https://codeload.github.com/acme/one/tar.gz/HEAD"]
        # a skill you wrote has nothing to check
        await _create(c)
        assert (await c.post("/api/skills/lead-follow-up/check-update", json={})).status_code == 422
    finally:
        await c.aclose()


async def test_bad_url_sentence(app):
    c = await _signup(app, "a@x.io")
    try:
        for url in (
            "https://gitlab.com/a/b",
            "http://github.com/a/b",
            "https://evil.com/github.com/a/b",
            "https://github.com/a",
            "not a url",
            "https://github.com/a/b/tree/main/../x",
        ):
            for route in ("/api/skills/import/preview", "/api/skills/import"):
                r = await c.post(route, json={"url": url})
                assert r.status_code == 422, url
                assert (
                    r.json()["detail"] == "Paste a link to a GitHub folder that holds a SKILL.md."
                )
        _stub_github(app, None, status=404)
        r = await c.post("/api/skills/import", json={"url": "https://github.com/a/b"})
        assert r.status_code == 422 and "download" in r.json()["detail"]
        assert "codeload" not in r.text
    finally:
        await c.aclose()


async def test_archive_too_large(app):
    c = await _signup(app, "a@x.io")
    try:
        _stub_github(app, b"\x00" * (20 * 1024 * 1024 + 10))
        r = await c.post("/api/skills/import", json={"url": "https://github.com/a/b"})
        assert r.status_code == 422
        assert r.json()["detail"] == "That repository is too large to import (over 20 MB)."
    finally:
        await c.aclose()


async def _seed_starter(app):
    async with app.state.sessionmaker() as s:
        sk = Skill(owner_id=None, name="starter-skill", description="s", source="zerolag")
        s.add(sk)
        await s.flush()
        from zerolag.skills.models import SkillVersion

        s.add(SkillVersion(skill_id=sk.id, version=1, description="s", body="b", author="zerolag"))
        await s.commit()


async def test_starter_edit_forbidden(app):
    c = await _signup(app, "a@x.io")
    try:
        await _seed_starter(app)
        assert "starter-skill" in await _names(app, c)
        locked = "Zerolag's skills can't be changed; copy it to make your own."
        r = await c.put(
            "/api/skills/starter-skill", json={"description": "d", "body": "b", "files": {}}
        )
        assert r.status_code == 403 and r.json()["detail"] == locked
        assert (await c.delete("/api/skills/starter-skill")).status_code == 403
        assert (await c.post("/api/skills/starter-skill/check-update", json={})).status_code == 403
        # the name is reserved
        assert (await _create(c, name="starter-skill")).status_code == 422
        r = await c.post("/api/skills/starter-skill/copy", json={"new_name": "my-copy"})
        assert r.status_code == 201
        d = (await c.get("/api/skills/my-copy")).json()
        assert (d["source"], d["body"]) == ("yours", "b")
        assert (
            await c.post("/api/skills/starter-skill/copy", json={"new_name": "my-copy"})
        ).status_code == 422
    finally:
        await c.aclose()


async def test_starter_delegate_toggle_is_per_owner(app):
    a = await _signup(app, "a@x.io")
    b = await _signup(app, "b@x.io")
    try:
        await _seed_starter(app)
        r = await a.put("/api/skills/starter-skill/delegate", json={"enabled": False})
        assert r.status_code == 200 and r.json() == {"enabled": False}

        async def enabled(c):
            return {s["name"]: s["delegate_enabled"] for s in (await c.get("/api/skills")).json()}

        assert (await enabled(a))["starter-skill"] is False
        assert (await enabled(b))["starter-skill"] is True
        assert (
            await a.put("/api/skills/starter-skill/delegate", json={"enabled": True})
        ).status_code == 200
        assert (await enabled(a))["starter-skill"] is True
    finally:
        await a.aclose()
        await b.aclose()


async def test_delegate_on_for_token_only_skill_accepts_latest(app):
    c = await _signup(app, "a@x.io")
    try:
        me = (await c.get("/api/auth/me")).json()["id"]
        async with app.state.sessionmaker() as s:
            await library.save(
                s,
                me,
                ParsedSkill(name="from-token", description="d", body="t1"),
                source="yours",
                token_id="ptk_x",
            )
            await s.commit()
        row = next(s for s in (await c.get("/api/skills")).json() if s["name"] == "from-token")
        assert row["delegate_enabled"] is False and row["pending_token_version"] == 1
        assert (
            await c.put("/api/skills/from-token/delegate", json={"enabled": True})
        ).status_code == 200
        row = next(s for s in (await c.get("/api/skills")).json() if s["name"] == "from-token")
        assert row["delegate_enabled"] is True and row["pending_token_version"] is None
        # a later token edit is pending until accepted
        async with app.state.sessionmaker() as s:
            await library.save(
                s,
                me,
                ParsedSkill(name="from-token", description="d", body="t2"),
                source="yours",
                token_id="ptk_x",
            )
            await s.commit()
        row = next(s for s in (await c.get("/api/skills")).json() if s["name"] == "from-token")
        assert row["pending_token_version"] == 2
        assert (
            await c.post("/api/skills/from-token/accept", json={"version": 2})
        ).status_code == 200
        row = next(s for s in (await c.get("/api/skills")).json() if s["name"] == "from-token")
        assert row["pending_token_version"] is None
        assert (
            await c.post("/api/skills/from-token/accept", json={"version": 9})
        ).status_code == 404
    finally:
        await c.aclose()


async def test_other_owner_cant_read(app):
    a = await _signup(app, "a@x.io")
    b = await _signup(app, "b@x.io")
    try:
        await _create(a)
        assert await _names(app, b) == []
        for method, path, body in [
            ("GET", "/api/skills/lead-follow-up", None),
            ("PUT", "/api/skills/lead-follow-up", {"description": "d", "body": "x", "files": {}}),
            ("DELETE", "/api/skills/lead-follow-up", None),
            ("POST", "/api/skills/lead-follow-up/copy", {"new_name": "mine"}),
            ("PUT", "/api/skills/lead-follow-up/delegate", {"enabled": True}),
            ("POST", "/api/skills/lead-follow-up/accept", {"version": 1}),
        ]:
            r = await b.request(method, path, json=body)
            assert r.status_code == 404, (method, path)
        assert (await a.get("/api/skills/lead-follow-up")).json()["body"] == "v1"
    finally:
        await a.aclose()
        await b.aclose()


async def test_delete_pinned_refused(app):
    c = await _signup(app, "a@x.io")
    try:
        me = (await c.get("/api/auth/me")).json()["id"]
        await _create(c)
        async with app.state.sessionmaker() as s:
            p = Project(owner_id=me, title="Sales bot", prompt="p", status="prd")
            s.add(p)
            await s.flush()
            s.add(
                PrdVersion(
                    project_id=p.id,
                    owner_id=me,
                    version=1,
                    data={"skills": [{"name": "lead-follow-up", "version": 1}]},
                )
            )
            await s.commit()
            pid = p.id
        d = (await c.get("/api/skills/lead-follow-up")).json()
        assert d["used_by"] == [{"agent_id": pid, "title": "Sales bot", "version": 1}]
        row = next(s for s in (await c.get("/api/skills")).json() if s["name"] == "lead-follow-up")
        assert row["used_by"] == 1
        r = await c.delete("/api/skills/lead-follow-up")
        assert r.status_code == 409 and "Sales bot" in r.json()["detail"]
        assert "lead-follow-up" in await _names(app, c)
        async with app.state.sessionmaker() as s:
            pv = (
                await s.execute(select(PrdVersion).where(PrdVersion.project_id == pid))
            ).scalar_one()
            pv.data = {"skills": []}
            await s.commit()
        assert (await c.delete("/api/skills/lead-follow-up")).status_code == 200
        assert await _names(app, c) == []
    finally:
        await c.aclose()


async def test_archive_with_too_many_files(app):
    c = await _signup(app, "a@x.io")
    try:
        files = {"SKILL.md": _md(name="big").encode()}
        files.update({f"f{i}": b"" for i in range(5001)})
        _stub_github(app, _tarball(files))
        r = await c.post("/api/skills/import", json={"url": "https://github.com/a/b"})
        assert r.status_code == 422
        assert r.json()["detail"] == "That repository has too many files to import."
        assert await _names(app, c) == []
    finally:
        await c.aclose()


async def test_name_collisions_on_upload_and_import(app):
    c = await _signup(app, "a@x.io")
    try:
        refused = "You already have a skill called {} . Rename it or delete the other one first."
        up = {"file": ("SKILL.md", _md(name="mine").encode())}
        assert (await c.post("/api/skills/upload", files=up)).json()["version"] == 1
        # upload over a skill you wrote: a new version
        up = {"file": ("SKILL.md", _md(name="mine", body="two").encode())}
        assert (await c.post("/api/skills/upload", files=up)).json()["version"] == 2
        # importing over a skill you wrote: refused
        _stub_github(app, _tarball({"SKILL.md": _md(name="mine").encode()}))
        r = await c.post("/api/skills/import", json={"url": "https://github.com/a/mine"})
        assert r.status_code == 422
        assert r.json()["detail"] == refused.format("mine").replace(" .", ".")
        # import, then upload over the imported skill: refused
        _stub_github(app, _tarball({"SKILL.md": _md(name="pdf").encode()}))
        url = "https://github.com/a/pdf"
        assert (await c.post("/api/skills/import", json={"url": url})).status_code == 201
        up = {"file": ("SKILL.md", _md(name="pdf", body="x").encode())}
        r = await c.post("/api/skills/upload", files=up)
        assert r.status_code == 422 and "already have a skill called pdf" in r.json()["detail"]
        # the same link again: a new version; another link with that name: refused
        r = await c.post("/api/skills/import", json={"url": url})
        assert r.status_code == 201 and r.json()["version"] == 2
        r = await c.post("/api/skills/import", json={"url": "https://github.com/other/pdf"})
        assert r.status_code == 422 and "already have a skill called pdf" in r.json()["detail"]
        assert (await c.get("/api/skills/pdf")).json()["version"] == 2
    finally:
        await c.aclose()
