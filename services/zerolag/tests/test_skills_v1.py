"""Your AI tool manages skills: `/v1/skills` and the `/mcp` skill tools. Read lists and reads;
build creates, uploads, imports and edits; never delete, never Delegate's switch. A token's
version is the token's and never moves what Delegate uses until the owner accepts it."""

# ruff: noqa: F401, F811

import io
import zipfile

import pytest
from sqlalchemy import select
from test_account_mcp import _error, _events, running, session
from test_generate_build import _login
from test_outside_routes import _assert_public_headers, _auth
from test_outside_tasks import running_app, settings
from test_personal_tokens import _make
from test_skills_routes import _md, _stub_github, _tarball

from zerolag.app import STARTER_SKILLS_DIR
from zerolag.skills import library
from zerolag.skills.models import Skill, SkillPref, SkillVersion

NEEDS_BUILD = {"detail": "This token needs the build permission for that."}
NEEDS_READ = {"detail": "This token needs the read permission for that."}
STARTER = "Zerolag's skills can't be changed; copy it to make your own."
BODY = {"name": "lead-follow-up", "description": "Follow up on leads", "body": "Write it."}


async def _tokens(app, oid):
    _r, reader = await _make(app, oid, permissions=["read"])
    _b, builder = await _make(app, oid, permissions=["build"])
    return _auth(reader), _auth(builder), _b


async def _owner_skill(app, oid, name="mine", body="v1"):
    from zerolag.skills.format import ParsedSkill

    async with app.state.sessionmaker() as db:
        doc = await library.save(
            db,
            oid,
            ParsedSkill(name=name, description="d", body=body, files={}, license=None),
            source="yours",
        )
        await db.commit()
    return doc


async def test_read_token_lists(app, client):
    _c, oid = await _login(app)
    await _owner_skill(app, oid)
    reader, _b, _row = await _tokens(app, oid)
    r = await client.get("/v1/skills", headers=reader)
    assert r.status_code == 200, r.text
    _assert_public_headers(r)
    rows = {s["name"]: s for s in r.json()["skills"]}
    assert rows["mine"]["version"] == 1 and rows["mine"]["source"] == "yours"
    assert rows["mine"]["description"] == {"untrusted": True, "data": "d"}
    one = (await client.get("/v1/skills/mine", headers=reader)).json()
    assert one["body"] == {"untrusted": True, "data": "v1"}
    assert one["files"] == {"untrusted": True, "data": {}}
    assert one["versions"][0]["author"] == "owner"
    miss = await client.get("/v1/skills/nope", headers=reader)
    assert miss.status_code == 404
    other = await client.get("/v1/skills/nope", headers=_auth("zlp_junk"))
    assert other.status_code == 401


async def test_read_token_cant_save(app, client):
    _c, oid = await _login(app)
    await _owner_skill(app, oid)
    reader, _b, _row = await _tokens(app, oid)
    for method, path, kw in (
        ("post", "/v1/skills", {"json": BODY}),
        ("post", "/v1/skills/import", {"json": {"url": "https://github.com/a/b"}}),
        ("post", "/v1/skills/upload", {"files": {"file": ("SKILL.md", _md())}}),
        ("put", "/v1/skills/mine", {"json": {"description": "d", "body": "x"}}),
    ):
        r = await getattr(client, method)(path, headers=reader, **kw)
        assert (r.status_code, r.json()) == (403, NEEDS_BUILD), path
    # a build token reads too (it implies read)
    _r, build_only = await _make(app, oid, permissions=["build"])
    assert (await client.get("/v1/skills", headers=_auth(build_only))).status_code == 200
    # a token with neither
    _u, use_only = await _make(app, oid, permissions=["use"])
    r = await client.get("/v1/skills", headers=_auth(use_only))
    assert (r.status_code, r.json()) == (403, NEEDS_READ)


async def test_build_token_creates_with_delegate_off(app, client):
    _c, oid = await _login(app)
    _reader, builder, row = await _tokens(app, oid)
    r = await client.post("/v1/skills", json=BODY, headers=builder)
    assert r.status_code == 201, r.text
    assert r.json() == {"name": "lead-follow-up", "version": 1}
    async with app.state.sessionmaker() as db:
        skill = await db.scalar(select(Skill).where(Skill.owner_id == oid))
        v = await db.get(SkillVersion, (skill.id, 1))
        pref = await db.get(SkillPref, (oid, skill.id))
        assert (v.author, v.token_id) == ("token", row.id)
        assert pref is not None and pref.delegate_enabled is False
        assert await library.delegate_doc(db, oid, skill) is None
    again = await client.post("/v1/skills", json=BODY, headers=builder)
    assert (again.status_code, again.json()) == (
        422,
        {"detail": "You already have a skill with that name."},
    )
    bad = await client.post("/v1/skills", json={"name": "x"}, headers=builder)
    assert bad.status_code == 422 and "detail" in bad.json()
    starter = await client.post("/v1/skills", json={**BODY, "name": "x" * 70}, headers=builder)
    assert starter.status_code == 422


async def test_token_edit_not_used_by_delegate_until_accepted(app, client):
    c, oid = await _login(app)
    await _owner_skill(app, oid, "mine", "owner text")
    _reader, builder, _row = await _tokens(app, oid)
    r = await client.put(
        "/v1/skills/mine", json={"description": "d", "body": "token text"}, headers=builder
    )
    assert (r.status_code, r.json()) == (200, {"name": "mine", "version": 2})
    async with app.state.sessionmaker() as db:
        skill = await db.scalar(select(Skill).where(Skill.owner_id == oid))
        doc = await library.delegate_doc(db, oid, skill)
        assert (doc.version, doc.body) == (1, "owner text")
    got = (await c.get("/api/skills/mine")).json()
    assert got["pending_token_version"] == 2
    assert (await c.post("/api/skills/mine/accept", json={"version": 2})).status_code == 200
    async with app.state.sessionmaker() as db:
        skill = await db.scalar(select(Skill).where(Skill.owner_id == oid))
        assert (await library.delegate_doc(db, oid, skill)).body == "token text"
    # a starter skill is never edited by a token
    async with app.state.sessionmaker() as db:
        await library.sync_starters(db, STARTER_SKILLS_DIR)
        await db.commit()
        starter = await db.scalar(select(Skill.name).where(Skill.owner_id.is_(None)))
    if starter:
        r = await client.put(
            f"/v1/skills/{starter}", json={"description": "d", "body": "x"}, headers=builder
        )
        assert (r.status_code, r.json()) == (403, {"detail": STARTER})
    r = await client.put(
        "/v1/skills/ghost", json={"description": "d", "body": "x"}, headers=builder
    )
    assert r.status_code == 404


async def test_token_upload_and_import_follow_the_collision_rules(app, client):
    _c, oid = await _login(app)
    _reader, builder, row = await _tokens(app, oid)
    up = await client.post(
        "/v1/skills/upload", files={"file": ("SKILL.md", _md("up-skill"))}, headers=builder
    )
    assert (up.status_code, up.json()) == (201, {"name": "up-skill", "version": 1})
    up2 = await client.post(
        "/v1/skills/upload",
        files={"file": ("SKILL.md", _md("up-skill", body="b2"))},
        headers=builder,
    )
    assert up2.json() == {"name": "up-skill", "version": 2}
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("my-skill/SKILL.md", _md("zip-skill"))
        z.writestr("__MACOSX/._x", "junk")
    z = await client.post(
        "/v1/skills/upload", files={"file": ("s.zip", buf.getvalue())}, headers=builder
    )
    assert z.status_code == 201, z.text
    notype = await client.post("/v1/skills/upload", json={"a": 1}, headers=builder)
    assert notype.status_code == 415

    archive = _tarball({"skills/gh-skill/SKILL.md": _md("gh-skill").encode()})
    _stub_github(app, archive)
    link = "https://github.com/acme/repo/tree/main/skills/gh-skill"
    imp = await client.post("/v1/skills/import", json={"url": link}, headers=builder)
    assert (imp.status_code, imp.json()["name"], imp.json()["version"]) == (201, "gh-skill", 1)
    again = await client.post("/v1/skills/import", json={"url": link}, headers=builder)
    assert again.json()["version"] == 2
    # a name you wrote is not overwritten by an import
    await _owner_skill(app, oid, "gh-skill2")
    _stub_github(app, _tarball({"skills/gh-skill2/SKILL.md": _md("gh-skill2").encode()}))
    clash = await client.post(
        "/v1/skills/import",
        json={"url": "https://github.com/acme/repo/tree/main/skills/gh-skill2"},
        headers=builder,
    )
    assert clash.status_code == 422
    assert clash.json()["detail"] == (
        "You already have a skill called gh-skill2. Rename it or delete the other one first."
    )
    async with app.state.sessionmaker() as db:
        vs = list(await db.scalars(select(SkillVersion).where(SkillVersion.token_id == row.id)))
    assert vs and all(v.author == "token" for v in vs)


async def test_token_cant_delete_or_toggle(app, client):
    _c, oid = await _login(app)
    await _owner_skill(app, oid)
    _reader, builder, _row = await _tokens(app, oid)
    for method, path in (
        ("delete", "/v1/skills/mine"),
        ("put", "/v1/skills/mine/delegate"),
        ("post", "/v1/skills/mine/accept"),
    ):
        r = await getattr(client, method)(path, headers=builder)
        assert r.status_code == 404, (method, path)
    async with app.state.sessionmaker() as db:
        assert await db.scalar(select(Skill).where(Skill.name == "mine")) is not None


async def test_audit_records_token(app, client):
    _c, oid = await _login(app)
    _reader, builder, row = await _tokens(app, oid)
    await client.post("/v1/skills", json=BODY, headers=builder)
    await client.get("/v1/skills", headers=builder)
    await client.put("/v1/skills/ghost", json={"description": "d", "body": "x"}, headers=builder)
    events = [(e.call, e.outcome, e.status) for e in await _events(app, row.id)]
    assert events == [
        ("skill_create", "done", 201),
        ("skills_list", "done", 200),
        ("skill_edit", "refused", 404),
    ]


async def test_mcp_tools_listed_by_permission(running):
    app = running
    _c, oid = await _login(app)
    for perms, want in (
        (["read"], {"skills_list", "skill_get"}),
        (["build"], {"skills_list", "skill_get", "skill_save", "skill_import"}),
        (["use"], set()),
    ):
        _row, plain = await _make(app, oid, permissions=perms)
        async with session(app, plain) as mcp:
            names = {t.name for t in (await mcp.list_tools()).tools}
        assert names & {"skills_list", "skill_get", "skill_save", "skill_import"} == want, perms


async def test_mcp_tools_work_and_are_audited(running):
    app = running
    _c, oid = await _login(app)
    row, plain = await _make(app, oid, permissions=["build"])
    reader, read_plain = await _make(app, oid, permissions=["read"])
    async with session(app, plain) as mcp:
        r = await mcp.call_tool("skill_save", BODY)
        assert not r.is_error, r.content
        assert r.structured_content == {"name": "lead-follow-up", "version": 1}
        r = await mcp.call_tool(
            "skill_save", {"name": "lead-follow-up", "description": "d2", "body": "new"}
        )
        assert r.structured_content == {"name": "lead-follow-up", "version": 2}
        got = await mcp.call_tool("skill_get", {"name": "lead-follow-up"})
        assert got.structured_content["body"] == {"untrusted": True, "data": "new"}
        listed = await mcp.call_tool("skills_list", {})
        assert [s["name"] for s in listed.structured_content["skills"]] == ["lead-follow-up"]
        bad = await mcp.call_tool("skill_import", {"url": "https://example.com/x"})
        assert bad.is_error
    async with session(app, read_plain) as mcp:
        denied = await mcp.call_tool("skill_save", BODY)
        assert _error(denied).endswith(": " + NEEDS_BUILD["detail"])
    events = [(e.call, e.outcome) for e in await _events(app, row.id)]
    assert events[:2] == [("skill_save", "done"), ("skill_save", "done")]
    assert ("skill_import", "refused") in events
    refused = [(e.call, e.outcome, e.status) for e in await _events(app, reader.id)]
    assert refused == [("skill_save", "refused", 403)]


async def test_license_is_marked_untrusted_in_get_and_import(app, client):
    from zerolag.skills.format import ParsedSkill

    _c, oid = await _login(app)
    async with app.state.sessionmaker() as db:
        await library.save(
            db,
            oid,
            ParsedSkill(name="lic", description="d", body="b", files={}, license="MIT"),
            source="yours",
        )
        await db.commit()
    reader, builder, _row = await _tokens(app, oid)
    one = (await client.get("/v1/skills/lic", headers=reader)).json()
    assert one["license"] == {"untrusted": True, "data": "MIT"}
    _stub_github(app, _tarball({"skills/pdf/SKILL.md": _md("pdf").encode()}))
    imp = await client.post(
        "/v1/skills/import",
        json={"url": "https://github.com/acme/repo/tree/main/skills/pdf"},
        headers=builder,
    )
    assert imp.status_code == 201, imp.text
    assert imp.json()["license"] == {"untrusted": True, "data": "MIT"}


async def test_upload_is_refused_before_the_body_is_parsed(app, client, monkeypatch):
    from starlette.requests import Request

    parsed = []
    original = Request.form

    def spy(self, *a, **k):
        parsed.append(self.url.path)
        return original(self, *a, **k)

    monkeypatch.setattr(Request, "form", spy)
    _c, oid = await _login(app)
    _reader, builder, _row = await _tokens(app, oid)
    files = {"file": ("SKILL.md", _md("anon"))}
    r = await client.post("/v1/skills/upload", files=files, headers=_auth("zlp_junk"))
    assert r.status_code == 401
    r = await client.post("/v1/skills/upload", files=files)
    assert r.status_code == 401
    assert parsed == []
    # a token without build is refused too, still without parsing
    reader, _b, _row2 = await _tokens(app, oid)
    r = await client.post("/v1/skills/upload", files=files, headers=reader)
    assert r.status_code == 403 and parsed == []
    # a valid token with a body over the limit is refused by its declared size
    from zerolag.skills import manage

    big = {"content-length": str(manage.UPLOAD_LIMIT + 2 * 1024 * 1024), **builder}
    r = await client.post("/v1/skills/upload", content=b"x", headers=big)
    assert r.status_code == 413, r.text
    assert r.json()["detail"] == manage.TOO_LARGE_UPLOAD and parsed == []
