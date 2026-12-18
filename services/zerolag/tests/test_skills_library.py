from pathlib import Path

import pytest

from zerolag.accounts.models import User
from zerolag.builder.models import PrdVersion, Project
from zerolag.skills import library
from zerolag.skills.format import ParsedSkill, SkillError


def parsed(name="lead-follow-up", body="b1", description="d") -> ParsedSkill:
    return ParsedSkill(name=name, description=description, body=body)


async def _user(s, n="u1") -> str:
    u = User(email=f"{n}@x.io", password_hash="x")
    s.add(u)
    await s.flush()
    return u.id


async def test_owner_save_versions_and_delegate_version(app):
    async with app.state.sessionmaker() as s:
        o = await _user(s)
        d1 = await library.save(s, o, parsed(), source="yours")
        d2 = await library.save(s, o, parsed(body="b2"), source="yours")
        assert (d1.version, d2.version) == (1, 2)
        sk = await library.get(s, o, "lead-follow-up")
        assert (await library.delegate_doc(s, o, sk)).version == 2
        await library.accept_for_delegate(s, o, "lead-follow-up", 1)
        assert (await library.delegate_doc(s, o, sk)).version == 1
        await library.save(s, o, parsed(body="b3"), source="yours")
        assert (await library.delegate_doc(s, o, sk)).version == 3  # pref moves with owner saves


async def test_token_save_leaves_delegate_version(app):
    async with app.state.sessionmaker() as s:
        o = await _user(s)
        await library.save(s, o, parsed(), source="yours")
        await library.save(s, o, parsed(body="t"), source="yours", token_id="tok_1")
        sk = await library.get(s, o, "lead-follow-up")
        assert (await library.resolve(s, o, sk.name, None)).version == 2
        assert (await library.delegate_doc(s, o, sk)).version == 1
        await library.accept_for_delegate(s, o, sk.name, 2)
        assert (await library.delegate_doc(s, o, sk)).version == 2


async def test_token_created_skill_starts_delegate_off(app):
    async with app.state.sessionmaker() as s:
        o = await _user(s)
        await library.save(s, o, parsed(), source="yours", token_id="tok_1")
        sk = await library.get(s, o, "lead-follow-up")
        assert await library.delegate_doc(s, o, sk) is None


async def test_starter_name_reserved(app, tmp_path: Path):
    root = tmp_path / "skills" / "inbox-triage"
    root.mkdir(parents=True)
    (root / "SKILL.md").write_text("---\nname: inbox-triage\ndescription: d\n---\nbody")
    async with app.state.sessionmaker() as s:
        o = await _user(s)
        assert await library.sync_starters(s, tmp_path / "skills") == 1
        with pytest.raises(SkillError, match="taken by one of Zerolag's skills"):
            await library.save(s, o, parsed(name="inbox-triage"), source="yours")
        assert [k.name for k in await library.visible(s, o)] == ["inbox-triage"]
        doc = await library.resolve(s, o, "inbox-triage", None)
        assert doc.source == "zerolag"


async def test_delete_refused_while_pinned(app):
    async with app.state.sessionmaker() as s:
        o = await _user(s)
        await library.save(s, o, parsed(), source="yours")
        p = Project(owner_id=o, title="A", prompt="p")
        s.add(p)
        await s.flush()
        s.add(
            PrdVersion(
                project_id=p.id,
                owner_id=o,
                version=1,
                data={"skills": [{"name": "lead-follow-up", "version": 1}]},
            )
        )
        await s.flush()
        with pytest.raises(SkillError, match="Remove it from these agents first: A."):
            await library.delete(s, o, "lead-follow-up")
        s.add(PrdVersion(project_id=p.id, owner_id=o, version=2, data={"skills": []}))
        await s.flush()
        await library.delete(s, o, "lead-follow-up")
        assert await library.get(s, o, "lead-follow-up") is None


async def test_sync_starters_adds_version_only_on_change(app, tmp_path: Path):
    f = tmp_path / "research-brief"
    f.mkdir()
    (f / "SKILL.md").write_text("---\nname: research-brief\ndescription: d\n---\none")
    async with app.state.sessionmaker() as s:
        assert await library.sync_starters(s, tmp_path) == 1
        assert await library.sync_starters(s, tmp_path) == 0
        (f / "SKILL.md").write_text("---\nname: research-brief\ndescription: d\n---\ntwo")
        assert await library.sync_starters(s, tmp_path) == 1
        assert await library.sync_starters(s, tmp_path / "missing") == 0


async def test_resolve_missing_version_is_none(app):
    async with app.state.sessionmaker() as s:
        o = await _user(s)
        await library.save(s, o, parsed(), source="yours")
        assert await library.resolve(s, o, "lead-follow-up", 9) is None
        assert await library.resolve(s, o, "nope", None) is None
