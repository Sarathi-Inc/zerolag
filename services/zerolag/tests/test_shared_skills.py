"""Level 10 plan 2c, Task 2: sharing skills in the library.

Priya shares a skill with her organisation, a department, or one colleague (a co-editor).
Rahul, a member, sees it in his library labelled with Priya's email, uses it in his agents and
his Delegate, and changes it only with an edit share; deleting and sharing stay Priya's. A
withdrawn share stops at once: agents pinning the skill skip it from their next run. Using an
agent of Priya's never lets Rahul read a skill it pins that isn't shared with him.
"""

import json
from datetime import UTC, datetime

import httpx
from sqlalchemy import select
from test_builder_employees import employee_prd
from test_builder_loop import PW
from test_generate_build import PRD
from test_personal_tokens import _make
from test_shared_team_and_skills import _delegate_ctx, _job_ctx

from zerolag.accounts.models import User
from zerolag.builder.models import PrdVersion, Project
from zerolag.builder.tools import dispatch
from zerolag.employees import spec as employee_spec
from zerolag.employees.identity import activate
from zerolag.orgs import service as orgs
from zerolag.orgs import shares
from zerolag.skills import library
from zerolag.skills import tools as skill_tools
from zerolag.skills.format import ParsedSkill

USE_ONLY = "This skill is shared with you to use. Only its owner or an editor can change it."
OWNER_ONLY = "Only the skill's owner can do that."
NO_SKILL = "There's no such skill in your library."
NOT_FOUND = {"detail": "Not found"}
EDIT = {"description": "brief d", "body": "Rahul's better brief"}


def _http(app) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


async def _person(app, email: str) -> tuple[httpx.AsyncClient, str]:
    c = _http(app)
    r = await c.post("/api/auth/signup", json={"email": email, "password": PW})
    assert r.status_code == 201
    return c, r.json()["id"]


async def _join(app, admin_id: str, user_id: str) -> None:
    async with app.state.sessionmaker() as db:
        admin, user = await db.get(User, admin_id), await db.get(User, user_id)
        invite = await orgs.invite(db, admin, user.email, "member")
        await orgs.accept(db, user, invite.id)
        await db.commit()


async def _people(app):
    """Priya and Rahul in Priya's organisation; Sam in an organisation of his own."""
    priya, pid = await _person(app, "priya@x.io")
    rahul, rid = await _person(app, "rahul@x.io")
    sam, sid = await _person(app, "sam@elsewhere.io")
    await _join(app, pid, rid)
    return (priya, pid), (rahul, rid), (sam, sid)


async def _skill(app, owner: str, name: str, body: str) -> None:
    async with app.state.sessionmaker() as db:
        parsed = ParsedSkill(name=name, description=f"{name} d", body=body, files={})
        await library.save(db, owner, parsed, source="yours")
        await db.commit()


async def _share_org(c: httpx.AsyncClient, name: str, level: str = "use") -> dict:
    r = await c.put(f"/api/skills/{name}/shares", json={"audience": "organisation", "level": level})
    assert r.status_code == 200, r.text
    return r.json()


async def _employee(app, owner: str, skills: list[dict] | None = None) -> str:
    data = {
        **employee_prd(),
        "modelTier": PRD["modelTier"],
        "version": 1,
        "changed": [],
        **({"skills": skills} if skills is not None else {}),
    }
    async with app.state.sessionmaker() as db:
        p = Project(owner_id=owner, title="Inbox", prompt="x", status="ready")
        db.add(p)
        await db.flush()
        db.add(
            PrdVersion(
                project_id=p.id, owner_id=owner, version=1, data=data, approved_at=datetime.now(UTC)
            )
        )
        await db.flush()
        await activate(db, p, 1)
        await db.commit()
        return p.id


async def _latest_skills(app, pid: str) -> list:
    async with app.state.sessionmaker() as db:
        row = await db.scalar(
            select(PrdVersion)
            .where(PrdVersion.project_id == pid)
            .order_by(PrdVersion.version.desc())
            .limit(1)
        )
        return row.data.get("skills")


async def _use(ctx, tools, name: str) -> str:
    tool = next(t for t in tools if t.name == skill_tools.USE_SKILL)
    return (await tool.run(ctx, {"name": name})).result["text"]


async def _close(*clients) -> None:
    for c in clients:
        await c.aclose()


async def test_shared_skill_listed_with_owner(app):
    (priya, pid), (rahul, rid), (sam, _sid) = await _people(app)
    await _skill(app, pid, "brief", "Priya's brief")
    await _skill(app, pid, "notes", "Priya's notes")
    await _skill(app, rid, "notes", "Rahul's notes")  # his own name wins in his library
    view = await _share_org(priya, "brief")
    assert [(s["audience_kind"], s["level"]) for s in view["shares"]] == [("organisation", "use")]
    await _share_org(priya, "notes")

    rows = (await rahul.get("/api/skills")).json()
    by_name: dict[str, list] = {}
    for row in rows:
        by_name.setdefault(row["name"], []).append(row)
    assert len(by_name["brief"]) == 1 and len(by_name["notes"]) == 1
    brief, notes = by_name["brief"][0], by_name["notes"][0]
    assert (brief["shared_by"], brief["level"], brief["owner_id"]) == ("priya@x.io", "use", pid)
    assert brief["delegate_enabled"] is False  # a colleague's skill waits to be turned on
    assert (notes["shared_by"], notes["level"]) == (None, "owner")
    one = await rahul.get("/api/skills/brief")
    assert one.status_code == 200, one.text
    assert (one.json()["body"], one.json()["shared_by"]) == ("Priya's brief", "priya@x.io")
    assert (await rahul.get("/api/skills/notes")).json()["body"] == "Rahul's notes"
    # Priya's own of the clashing name, by its owner
    theirs = await rahul.get("/api/skills/notes", params={"owner": pid})
    assert theirs.json()["body"] == "Priya's notes"
    # Priya's list doesn't label her own
    assert all(r["shared_by"] is None for r in (await priya.get("/api/skills")).json())
    # Someone outside the organisation sees none of it
    assert "brief" not in {r["name"] for r in (await sam.get("/api/skills")).json()}
    assert (await sam.get("/api/skills/brief")).status_code == 404
    assert (await sam.get("/api/skills/brief", params={"owner": pid})).status_code == 404
    await _close(priya, rahul, sam)


async def test_use_share_cannot_edit_edit_share_can(app):
    (priya, pid), (rahul, _rid), (sam, _sid) = await _people(app)
    await _skill(app, pid, "brief", "Priya's brief")
    await _share_org(priya, "brief")
    r = await rahul.put("/api/skills/brief", json=EDIT)
    assert (r.status_code, r.json()["detail"]) == (403, USE_ONLY)
    await _share_org(priya, "brief", "edit")
    r = await rahul.put("/api/skills/brief", json=EDIT)
    assert r.status_code == 200, r.text
    assert r.json() == {"name": "brief", "version": 2}
    mine = (await priya.get("/api/skills/brief")).json()
    assert mine["body"] == "Rahul's better brief"
    assert mine["versions"][0]["editor"] == "rahul@x.io"
    assert mine["versions"][1]["editor"] is None
    assert (await rahul.get("/api/skills/brief")).json()["level"] == "edit"

    # A co-editor: one colleague by name, at edit level
    await _skill(app, pid, "plan", "Priya's plan")
    assert (await rahul.put("/api/skills/plan", json=EDIT)).status_code == 404
    r = await priya.post("/api/skills/plan/coeditors", json={"email": "rahul@x.io"})
    assert r.status_code == 201, r.text
    [co] = r.json()["coeditors"]
    assert (co["email"], co["live"]) == ("rahul@x.io", True)
    assert (await rahul.put("/api/skills/plan", json=EDIT)).status_code == 200
    r = await priya.post("/api/skills/plan/coeditors", json={"email": "sam@elsewhere.io"})
    assert (r.status_code, r.json()["detail"]) == (
        422,
        "Only people in your organisation can be co-editors.",
    )
    r = await priya.delete(f"/api/skills/plan/coeditors/{co['share_id']}")
    assert r.status_code == 204
    assert (await rahul.get("/api/skills/plan")).status_code == 404
    await _close(priya, rahul, sam)


async def test_owner_only_delete_and_share(app):
    (priya, pid), (rahul, _rid), (sam, _sid) = await _people(app)
    await _skill(app, pid, "brief", "Priya's brief")
    view = await _share_org(priya, "brief", "edit")
    share_id = view["shares"][0]["id"]
    r = await rahul.delete("/api/skills/brief")
    assert (r.status_code, r.json()["detail"]) == (403, OWNER_ONLY)
    assert (await rahul.get("/api/skills/brief/shares")).status_code == 404
    r = await rahul.put("/api/skills/brief/shares", json={"audience": "only_me"})
    assert (r.status_code, r.json()) == (404, NOT_FOUND)
    r = await rahul.post("/api/skills/brief/coeditors", json={"email": "rahul@x.io"})
    assert (r.status_code, r.json()) == (404, NOT_FOUND)
    assert (await rahul.delete(f"/api/shares/{share_id}")).status_code == 404
    # Zerolag's skills belong to no one: nobody shares them
    async with app.state.sessionmaker() as db:
        from zerolag.skills.models import Skill, SkillVersion

        s = Skill(owner_id=None, name="starter-x", description="d", source="zerolag")
        db.add(s)
        await db.flush()
        db.add(SkillVersion(skill_id=s.id, version=1, description="d", body="b", author="zerolag"))
        await db.commit()
    r = await priya.put("/api/skills/starter-x/shares", json={"audience": "organisation"})
    assert r.status_code == 404
    # A level other than use or edit is refused
    r = await priya.put(
        "/api/skills/brief/shares", json={"audience": "organisation", "level": "manage"}
    )
    assert r.status_code == 400
    # Rahul still has it; the owner deletes it, and it's gone for him too
    assert (await rahul.get("/api/skills/brief")).status_code == 200
    assert (await priya.delete("/api/skills/brief")).status_code == 200
    assert (await rahul.get("/api/skills/brief")).status_code == 404
    await _close(priya, rahul, sam)


async def test_pin_resolves_in_owner_library_while_shared(app):
    (priya, pid), (rahul, rid), (sam, _sid) = await _people(app)
    await _skill(app, pid, "brief", "Priya's brief")
    await _skill(app, pid, "secret", "Priya's secret")  # not shared
    await _share_org(priya, "brief")
    emp = await _employee(app, rid)
    r = await rahul.put(f"/api/agents/{emp}/skills", json=[{"name": "brief"}])
    assert r.status_code == 200, r.text
    assert await _latest_skills(app, emp) == [{"name": "brief", "version": 1, "ownerId": pid}]
    ctx = await _job_ctx(app, rid, emp)
    spec = await employee_spec.build(ctx)
    assert "- brief: brief d" in spec.system_prompt
    assert "Priya's brief" in await _use(ctx, spec.tools, "brief")
    # Priya's change doesn't move the pin
    await _skill(app, pid, "brief", "Priya's brief v2")
    spec = await employee_spec.build(await _job_ctx(app, rid, emp))
    assert "v2" not in await _use(ctx, spec.tools, "brief")
    # A skill not shared with him can't be pinned, by name or by its owner
    for ref in ({"name": "secret"}, {"name": "secret", "ownerId": pid}):
        r = await rahul.put(f"/api/agents/{emp}/skills", json=[ref])
        assert r.status_code == 422 and "no skill called" in r.json()["detail"], r.text
    # His own skill of the same name later doesn't take the pin's place
    await _skill(app, rid, "brief", "Rahul's own brief")
    spec = await employee_spec.build(await _job_ctx(app, rid, emp))
    assert "Priya's brief" in await _use(ctx, spec.tools, "brief")
    await _close(priya, rahul, sam)


async def test_withdraw_stops_next_run(app):
    (priya, pid), (rahul, rid), (sam, _sid) = await _people(app)
    await _skill(app, pid, "brief", "Priya's brief")
    view = await _share_org(priya, "brief")
    emp = await _employee(app, rid, skills=[{"name": "brief", "version": 1, "ownerId": pid}])
    ctx = await _job_ctx(app, rid, emp)
    running = await employee_spec.build(ctx)
    assert "- brief: brief d" in running.system_prompt
    r = await priya.delete(f"/api/shares/{view['shares'][0]['id']}")
    assert r.status_code == 204
    spec = await employee_spec.build(await _job_ctx(app, rid, emp))
    assert "brief" not in spec.system_prompt
    # Even a run that listed it before can't load it any more
    assert await _use(ctx, running.tools, "brief") == "This skill isn't available."
    assert (await rahul.get("/api/skills/brief")).status_code == 404
    await _close(priya, rahul, sam)


async def test_use_of_agent_never_exposes_pinned_shared_skill_body_via_skills_api(app):
    (priya, pid), (rahul, rid), (sam, _sid) = await _people(app)
    cora, cid = await _person(app, "cora@x.io")
    await _join(app, pid, cid)
    await _skill(app, pid, "secret", "Priya's secret")
    await _skill(app, cid, "brief", "Cora's brief")
    r = await cora.post("/api/skills/brief/coeditors", json={"email": "priya@x.io"})
    assert r.status_code == 201, r.text
    lead = await _employee(
        app,
        pid,
        skills=[{"name": "secret", "version": 1}, {"name": "brief", "version": 1, "ownerId": cid}],
    )
    async with app.state.sessionmaker() as db:
        from zerolag.orgs import shares

        org_id = (await orgs.membership(db, pid)).org_id
        await shares.share(db, await db.get(User, pid), "agent", lead, "organisation", org_id)
        await db.commit()
    # Rahul's run of Priya's agent loads both pins, from their owners' libraries
    ctx = await _job_ctx(app, rid, lead)
    spec = await employee_spec.build(ctx)
    assert "Cora's brief" in await _use(ctx, spec.tools, "brief")
    assert "Priya's secret" in await _use(ctx, spec.tools, "secret")
    # ...but the skills API shows him neither
    names = {r["name"] for r in (await rahul.get("/api/skills")).json()}
    assert not {"secret", "brief"} & names
    for path, params in (
        ("/api/skills/secret", {}),
        ("/api/skills/secret", {"owner": pid}),
        ("/api/skills/brief", {"owner": cid}),
        ("/api/skills/brief/versions/1", {"owner": cid}),
        ("/api/skills/secret/versions/1", {"owner": pid}),
    ):
        assert (await rahul.get(path, params=params)).status_code == 404, path
    r = await rahul.post("/api/skills/brief/copy", json={"new_name": "mine"}, params={"owner": cid})
    assert r.status_code == 404
    _row, plaintext = await _make(app, rid, permissions=["read"])
    bearer = {"Authorization": f"Bearer {plaintext}"}
    listed = (await rahul.get("/v1/skills", headers=bearer)).json()["skills"]
    assert not {"secret", "brief"} & {s["name"] for s in listed}
    for path in ("/v1/skills/secret", "/v1/skills/brief"):
        assert (await rahul.get(path, headers=bearer)).status_code == 404
    await _close(priya, rahul, sam, cora)


async def test_delegate_uses_shared_skill_when_enabled(app):
    (priya, pid), (rahul, rid), (sam, _sid) = await _people(app)
    await _skill(app, pid, "brief", "Priya's brief")
    view = await _share_org(priya, "brief")
    tools, section = await skill_tools.for_delegate(await _delegate_ctx(app, rid))
    assert "brief" not in section  # off until he turns it on
    r = await rahul.put("/api/skills/brief/delegate", json={"enabled": True})
    assert r.status_code == 200, r.text
    ctx = await _delegate_ctx(app, rid)
    tools, section = await skill_tools.for_delegate(ctx)
    assert "- brief: brief d" in section
    assert "Priya's brief" in await _use(ctx, tools, "brief")
    # Priya's next version waits for him to accept it
    await _skill(app, pid, "brief", "Priya's brief v2")
    one = (await rahul.get("/api/skills/brief")).json()
    assert (one["delegate_version"], one["pending_token_version"]) == (1, 2)
    tools, _ = await skill_tools.for_delegate(ctx)
    assert "v2" not in await _use(ctx, tools, "brief")
    r = await rahul.post("/api/skills/brief/accept", json={"version": 2})
    assert r.status_code == 200
    tools, _ = await skill_tools.for_delegate(ctx)
    assert "v2" in await _use(ctx, tools, "brief")
    # Priya's own Delegate is unchanged by his choices; withdrawn, it's gone from his
    _t, own = await skill_tools.for_delegate(await _delegate_ctx(app, pid))
    assert "- brief: brief d" in own
    assert (await priya.delete(f"/api/shares/{view['shares'][0]['id']}")).status_code == 204
    _t, section = await skill_tools.for_delegate(await _delegate_ctx(app, rid))
    assert "brief" not in section
    assert await _use(ctx, tools, "brief") == "This skill isn't available."
    await _close(priya, rahul, sam)


async def test_token_sees_shared_skills_at_level(app):
    (priya, pid), (rahul, rid), (sam, sid) = await _people(app)
    await _skill(app, pid, "brief", "Priya's brief")
    await _share_org(priya, "brief")
    _r, reader = await _make(app, rid, permissions=["read"])
    _b, builder = await _make(app, rid, permissions=["build"])
    _s, outsider = await _make(app, sid, permissions=["read"])

    def auth(t: str) -> dict:
        return {"Authorization": f"Bearer {t}"}

    rows = {
        s["name"]: s for s in (await rahul.get("/v1/skills", headers=auth(reader))).json()["skills"]
    }
    assert (rows["brief"]["shared_by"], rows["brief"]["level"]) == ("priya@x.io", "use")
    one = await rahul.get("/v1/skills/brief", headers=auth(reader))
    assert one.json()["body"] == {"untrusted": True, "data": "Priya's brief"}
    r = await rahul.put("/v1/skills/brief", headers=auth(builder), json=EDIT)
    assert (r.status_code, r.json()["detail"]) == (403, USE_ONLY)
    await _share_org(priya, "brief", "edit")
    r = await rahul.put("/v1/skills/brief", headers=auth(builder), json=EDIT)
    assert r.status_code == 200, r.text
    versions = (await priya.get("/api/skills/brief")).json()["versions"]
    assert (versions[0]["author"], versions[0]["editor"]) == ("token", "rahul@x.io")
    # A token of someone it isn't shared with finds nothing
    assert (await sam.get("/v1/skills/brief", headers=auth(outsider))).status_code == 404
    listed = (await sam.get("/v1/skills", headers=auth(outsider))).json()["skills"]
    assert "brief" not in {s["name"] for s in listed}
    await _close(priya, rahul, sam)


# --- review fixes -----------------------------------------------------------------------------


async def _colleague(app, admin_id: str, email: str) -> tuple[httpx.AsyncClient, str]:
    c, uid = await _person(app, email)
    await _join(app, admin_id, uid)
    return c, uid


async def test_coeditor_version_waits_for_owner_delegate(app):
    """A co-editor's save is not the owner's say-so: the owner's Delegate stays on the
    version it used, and the co-editor's shows as waiting until the owner accepts it."""
    (priya, pid), (rahul, _rid), (sam, _sid) = await _people(app)
    await _skill(app, pid, "brief", "Priya's brief")
    r = await priya.post("/api/skills/brief/coeditors", json={"email": "rahul@x.io"})
    assert r.status_code == 201, r.text
    assert (await rahul.put("/api/skills/brief", json=EDIT)).status_code == 200
    ctx = await _delegate_ctx(app, pid)
    tools, section = await skill_tools.for_delegate(ctx)
    assert "- brief: brief d" in section
    assert "Rahul's better brief" not in await _use(ctx, tools, "brief")
    one = (await priya.get("/api/skills/brief")).json()
    assert (one["delegate_version"], one["pending_token_version"]) == (1, 2)
    listed = {s["name"]: s for s in (await priya.get("/api/skills")).json()}
    assert listed["brief"]["pending_token_version"] == 2
    assert (await priya.post("/api/skills/brief/accept", json={"version": 2})).status_code == 200
    tools, _ = await skill_tools.for_delegate(ctx)
    assert "Rahul's better brief" in await _use(ctx, tools, "brief")
    # Her own next save is hers: Delegate follows it
    await _skill(app, pid, "brief", "Priya's brief v3")
    tools, _ = await skill_tools.for_delegate(ctx)
    assert "v3" in await _use(ctx, tools, "brief")
    await _close(priya, rahul, sam)


async def test_pin_owner_carried_only_for_unchanged_pin(app):
    (priya, pid), (rahul, _rid), (sam, _sid) = await _people(app)
    cora, cid = await _colleague(app, pid, "cora@x.io")
    await _skill(app, cid, "brief", "Cora's brief")
    await _skill(app, cid, "brief", "Cora's brief v2")
    r = await cora.post("/api/skills/brief/coeditors", json={"email": "priya@x.io"})
    assert r.status_code == 201, r.text
    await _skill(app, pid, "brief", "Priya's own brief")
    emp = await _employee(app, pid, skills=[{"name": "brief", "version": 2, "ownerId": cid}])
    # The pin unchanged (no version, no owner): it stays Cora's, at its version
    r = await priya.put(f"/api/agents/{emp}/skills", json=[{"name": "brief"}])
    assert r.status_code == 200, r.text
    assert await _latest_skills(app, emp) == [{"name": "brief", "version": 2, "ownerId": cid}]
    # A version without an owner means her own skill
    r = await priya.put(f"/api/agents/{emp}/skills", json=[{"name": "brief", "version": 1}])
    assert r.status_code == 200, r.text
    assert await _latest_skills(app, emp) == [{"name": "brief", "version": 1}]
    # Back to Cora's, then her own by owner: Cora's version 2 isn't carried to her own skill
    r = await priya.put(
        f"/api/agents/{emp}/skills", json=[{"name": "brief", "version": 2, "ownerId": cid}]
    )
    assert r.status_code == 200, r.text
    r = await priya.put(f"/api/agents/{emp}/skills", json=[{"name": "brief", "ownerId": pid}])
    assert r.status_code == 200, r.text
    assert await _latest_skills(app, emp) == [{"name": "brief", "version": 1}]
    await _close(priya, rahul, sam, cora)


async def test_third_party_withdraw_stops_shared_employee_pin(app):
    """Rahul runs Priya's employee, which pins Cora's skill shared with Priya. Cora
    withdraws it from Priya: Rahul's next run of the employee goes without it."""
    (priya, pid), (rahul, rid), (sam, _sid) = await _people(app)
    cora, cid = await _colleague(app, pid, "cora@x.io")
    await _skill(app, cid, "brief", "Cora's brief")
    r = await cora.post("/api/skills/brief/coeditors", json={"email": "priya@x.io"})
    assert r.status_code == 201, r.text
    share_id = r.json()["coeditors"][0]["share_id"]
    lead = await _employee(app, pid, skills=[{"name": "brief", "version": 1, "ownerId": cid}])
    async with app.state.sessionmaker() as db:
        from zerolag.orgs import shares

        org_id = (await orgs.membership(db, pid)).org_id
        await shares.share(db, await db.get(User, pid), "agent", lead, "organisation", org_id)
        await db.commit()
    ctx = await _job_ctx(app, rid, lead)
    spec = await employee_spec.build(ctx)
    assert "Cora's brief" in await _use(ctx, spec.tools, "brief")
    r = await cora.delete(f"/api/skills/brief/coeditors/{share_id}")
    assert r.status_code == 204
    spec = await employee_spec.build(await _job_ctx(app, rid, lead))
    assert "brief" not in spec.system_prompt
    assert await _use(ctx, spec.tools, "brief") == "This skill isn't available."
    await _close(priya, rahul, sam, cora)


async def test_coeditor_leaves_skill(app):
    (priya, pid), (rahul, _rid), (sam, _sid) = await _people(app)
    await _skill(app, pid, "brief", "Priya's brief")
    r = await priya.post("/api/skills/brief/coeditors", json={"email": "rahul@x.io"})
    assert r.status_code == 201, r.text
    # Someone who isn't a co-editor has nothing to leave
    assert (await sam.delete("/api/skills/brief/coeditors/me")).status_code == 404
    assert (await rahul.get("/api/skills/brief")).status_code == 200
    assert (await rahul.delete("/api/skills/brief/coeditors/me")).status_code == 204
    assert (await rahul.get("/api/skills/brief")).status_code == 404
    assert (await rahul.delete("/api/skills/brief/coeditors/me")).status_code == 404
    assert (await priya.get("/api/skills/brief/shares")).json()["coeditors"] == []
    await _close(priya, rahul, sam)


def test_switching_a_pins_owner_is_a_risky_change():
    from types import SimpleNamespace

    from zerolag.builder.prd import SkillRef
    from zerolag.builder.tools import _adds_owner_things
    from zerolag.public_api.risk import risky_additions

    own = {"skills": [{"name": "brief", "version": 1}]}
    cora = {"skills": [{"name": "brief", "version": 1, "ownerId": "usr_cora"}]}
    assert risky_additions(own, cora) == ['the skill "brief"']
    assert risky_additions(cora, own) == ['the skill "brief"']
    assert risky_additions(cora, cora) == []

    def plan(*refs: dict) -> SimpleNamespace:
        skills = [SkillRef.model_validate(r) for r in refs]
        return SimpleNamespace(knowledge=None, tools=[], skills=skills, employee=None)

    assert not _adds_owner_things(cora, plan({"name": "brief"}))  # unchanged
    assert _adds_owner_things(cora, plan({"name": "brief", "version": 1}))  # to the owner's own
    assert _adds_owner_things(own, plan({"name": "brief", "ownerId": "usr_cora"}))
    assert not _adds_owner_things(own, plan({"name": "brief", "version": 1}))


async def test_used_by_lists_only_the_viewers_own_agents(app):
    """A colleague viewing a shared skill sees only their own agents using it (Studio and
    /v1), never the skill owner's; and they can't move the owner's agents to a new version."""
    (priya, pid), (rahul, rid), (sam, _sid) = await _people(app)
    await _skill(app, pid, "brief", "Priya's brief")
    await _share_org(priya, "brief")
    hers = await _employee(app, pid, [{"name": "brief", "version": 1}])
    his = await _employee(app, rid, [{"name": "brief", "version": 1, "ownerId": pid}])
    r = await priya.put("/api/skills/brief", json=EDIT)  # v2: both agents are behind
    assert r.status_code == 200, r.text

    one = (await rahul.get("/api/skills/brief")).json()
    assert [u["agent_id"] for u in one["used_by"]] == [his]
    [row] = [s for s in (await rahul.get("/api/skills")).json() if s["name"] == "brief"]
    assert row["used_by"] == 1
    mine = (await priya.get("/api/skills/brief")).json()
    assert [u["agent_id"] for u in mine["used_by"]] == [hers]
    [row] = [s for s in (await priya.get("/api/skills")).json() if s["name"] == "brief"]
    assert row["used_by"] == 1

    # /v1 lists no agents at all
    _r, reader = await _make(app, rid, permissions=["read"])
    v1 = await rahul.get("/v1/skills/brief", headers={"Authorization": f"Bearer {reader}"})
    assert v1.status_code == 200 and "used_by" not in v1.json()
    assert hers not in v1.text

    # "Update all agents" moves agents through the owner-only skills call: Priya's is refused
    r = await rahul.put(f"/api/agents/{hers}/skills", json=[{"name": "brief", "version": 2}])
    assert r.status_code == 404, r.text
    assert await _latest_skills(app, hers) == [{"name": "brief", "version": 1}]
    await _close(priya, rahul, sam)


async def test_builder_list_skills_names_no_colleague_to_an_outside_collaborator(app):
    """Helper mode: an outside collaborator's builder turn sees the colleague's skill the plan
    attaches, but not whose it is (an email of the owner's organisation). The owner and a
    co-editor (both of the organisation) still see it."""
    (priya, pid), (rahul, rid), (sam, _sid) = await _people(app)
    _amit, aid = await _colleague(app, pid, "amit@x.io")
    await _skill(app, aid, "brief", "Amit's brief")
    async with app.state.sessionmaker() as db:
        amit = await db.get(User, aid)
        entry = await library.get(db, aid, "brief")
        org_id = (await orgs.membership(db, aid)).org_id
        await shares.share(db, amit, "skill", entry.id, "organisation", org_id)
        await db.commit()
    agent = await _employee(app, pid, [{"name": "brief", "version": 1, "ownerId": aid}])

    async def listed(**kw) -> dict:
        async with app.state.sessionmaker() as db:
            project = await db.get(Project, agent)
            out = await dispatch("list_skills", {}, db=db, project=project, app=app, **kw)
        return next(r for r in json.loads(out.result) if r["name"] == "brief")

    assert (await listed())["sharedBy"] == "amit@x.io"
    async with app.state.sessionmaker() as db:
        rahul_user = await db.get(User, rid)
    assert (await listed(collaborator=True, editor=rahul_user))["sharedBy"] == "amit@x.io"
    outside = await listed(collaborator=True)
    assert "sharedBy" not in outside and "amit@x.io" not in json.dumps(outside)
    await _close(priya, rahul, sam, _amit)
