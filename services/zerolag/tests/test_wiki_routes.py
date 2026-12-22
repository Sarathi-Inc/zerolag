"""Level 10 plan 3, Task 3: company and department collections through the knowledge API.
Who sees which collection in which section and at which level, who changes and deletes it,
editors, sharing a personal collection, who pays for an upload, and what a deleted department
or a removed member leaves behind."""

import httpx
import pytest
from sqlalchemy import select
from test_builder_loop import PW
from test_knowledge_routes import ALPHA, _no_floor, _upload, _wait_jobs, kapp  # noqa: F401
from test_shared_employee_routes import _employee

from zerolag.accounts.models import User
from zerolag.knowledge import jobs
from zerolag.knowledge.models import AgentConnection, IngestJob, KbEditor, KbGroup
from zerolag.orgs import service as orgs
from zerolag.orgs import shares
from zerolag.proxy.tokens import ModelToken
from zerolag_knowledge.models import Document, KnowledgeBase

BASE = "/api/knowledge"
GONE = "That collection doesn't exist."
EDITORS_ONLY = "Only this collection's editors can change it."
DELETE_ONLY = "Only its editors or an admin can delete this collection."


def _http(app) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


class Person:
    def __init__(self, client: httpx.AsyncClient, user_id: str, email: str) -> None:
        self.c, self.id, self.email = client, user_id, email


async def _person(app, email: str) -> Person:
    c = _http(app)
    r = await c.post("/api/auth/signup", json={"email": email, "password": PW})
    assert r.status_code == 201, r.text
    return Person(c, r.json()["id"], email)


async def _join(app, admin: Person, person: Person) -> None:
    async with app.state.sessionmaker() as db:
        a, u = await db.get(User, admin.id), await db.get(User, person.id)
        invite = await orgs.invite(db, a, u.email, "member")
        await orgs.accept(db, u, invite.id)
        await db.commit()


async def _department(app, admin: Person, name: str, members: list[Person]) -> str:
    async with app.state.sessionmaker() as db:
        a = await db.get(User, admin.id)
        d = await orgs.create_department(db, a, name)
        await orgs.set_department_members(db, a, d.id, [m.id for m in members])
        await db.commit()
        return d.id


@pytest.fixture
async def company(kapp):  # noqa: F811
    """Priya (admin of Acme, in Sales), Rahul (in Sales), Sam (in neither department) and a
    stranger from another organisation."""
    priya = await _person(kapp, "priya@x.io")
    rahul = await _person(kapp, "rahul@x.io")
    sam = await _person(kapp, "sam@x.io")
    stranger = await _person(kapp, "stranger@y.io")
    for p in (rahul, sam):
        await _join(kapp, priya, p)
    async with kapp.state.sessionmaker() as db:
        await orgs.rename_organisation(db, await db.get(User, priya.id), "Acme")
        await db.commit()
    sales = await _department(kapp, priya, "Sales", [priya, rahul])
    people = {"priya": priya, "rahul": rahul, "sam": sam, "stranger": stranger, "sales": sales}
    yield people
    for p in (priya, rahul, sam, stranger):
        await p.c.aclose()


async def _create(p: Person, name: str, audience: dict | None = None) -> dict:
    body: dict = {"name": name}
    if audience is not None:
        body["audience"] = audience
    r = await p.c.post(f"{BASE}/bases", json=body)
    assert r.status_code == 201, r.text
    return r.json()


async def _listed(p: Person) -> list[dict]:
    r = await p.c.get(f"{BASE}/bases")
    assert r.status_code == 200, r.text
    return r.json()


async def _add_editor(p: Person, kb_id: str, email: str) -> httpx.Response:
    return await p.c.put(f"{BASE}/bases/{kb_id}/editors", json={"email": email})


async def test_list_sections_and_access(company):
    priya, rahul = company["priya"], company["rahul"]
    mine = await _create(priya, "Mine")
    handbook = await _create(priya, "Handbook", {"kind": "organisation"})
    pitches = await _create(priya, "Pitches", {"kind": "department", "id": company["sales"]})
    assert (handbook["group"], handbook["access"], handbook["can_read"]) == (
        "company",
        "manage",
        True,
    )
    notes = await _create(rahul, "Rahul notes")
    r = await rahul.c.put(
        f"{BASE}/bases/{notes['id']}/shares", json={"audience": "organisation", "level": "use"}
    )
    assert r.status_code == 200, r.text

    got = [
        (k["id"], k["group"], k["access"], k["can_read"], k["department"], k["owner_email"])
        for k in await _listed(priya)
    ]
    assert got == [
        (mine["id"], "personal", "manage", True, None, None),
        (handbook["id"], "company", "manage", True, None, None),
        (
            pitches["id"],
            "department",
            "manage",
            True,
            {"id": company["sales"], "name": "Sales"},
            None,
        ),
        (notes["id"], "personal", "use", True, None, "rahul@x.io"),
    ]
    got = [(k["id"], k["access"]) for k in await _listed(rahul)]
    assert got == [(notes["id"], "manage"), (handbook["id"], "use"), (pitches["id"], "use")]
    # Sam is in neither Sales nor anything shared beyond the organisation.
    got = [(k["id"], k["access"]) for k in await _listed(company["sam"])]
    assert got == [(handbook["id"], "use"), (notes["id"], "use")]
    assert await _listed(company["stranger"]) == []


async def test_starting_a_group_collection_needs_membership(company):
    sam = company["sam"]
    r = await sam.c.post(
        f"{BASE}/bases",
        json={"name": "X", "audience": {"kind": "department", "id": company["sales"]}},
    )
    assert r.status_code == 403
    assert r.json()["detail"] == "Only members of Sales can start one there."
    r = await company["stranger"].c.post(
        f"{BASE}/bases",
        json={"name": "X", "audience": {"kind": "department", "id": company["sales"]}},
    )
    assert r.status_code == 404
    made = await _create(sam, "Ours", {"kind": "organisation"})
    assert (made["group"], made["access"]) == ("company", "manage")
    editors = (await sam.c.get(f"{BASE}/bases/{made['id']}/editors")).json()
    assert editors == {"editors": [{"user_id": sam.id, "email": "sam@x.io"}]}


async def test_member_reads_but_cannot_change(company, kapp):  # noqa: F811
    priya, rahul = company["priya"], company["rahul"]
    handbook = (await _create(priya, "Handbook", {"kind": "organisation"}))["id"]
    r = await _upload(priya.c, f"{BASE}/bases/{handbook}/documents", "a.txt", ALPHA)
    assert r.status_code == 202, r.text
    await _wait_jobs(kapp)
    await _no_floor(kapp)
    docs = (await rahul.c.get(f"{BASE}/bases/{handbook}/documents")).json()
    assert [d["filename"] for d in docs] == ["a.txt"]
    r = await rahul.c.post(f"{BASE}/bases/{handbook}/search", json={"query": "Alpha plan"})
    assert r.status_code == 200 and r.json()["passages"]

    for r in (
        await _upload(rahul.c, f"{BASE}/bases/{handbook}/documents", "b.txt", ALPHA),
        await rahul.c.delete(f"{BASE}/documents/{docs[0]['id']}"),
        await rahul.c.patch(f"{BASE}/bases/{handbook}", json={"name": "Mine now"}),
        await rahul.c.patch(f"{BASE}/bases/{handbook}", json={"graph_enabled": True}),
        await _add_editor(rahul, handbook, "rahul@x.io"),
    ):
        assert r.status_code == 403, r.text
        assert r.json()["detail"] == EDITORS_ONLY
    assert [k["name"] for k in await _listed(priya) if k["id"] == handbook] == ["Handbook"]


async def test_editor_changes_group_collection(company, kapp):  # noqa: F811
    priya, rahul = company["priya"], company["rahul"]
    handbook = (await _create(priya, "Handbook", {"kind": "organisation"}))["id"]
    r = await _add_editor(priya, handbook, "RAHUL@x.io")
    assert r.status_code == 200, r.text
    assert {e["email"] for e in r.json()["editors"]} == {"priya@x.io", "rahul@x.io"}
    r = await _upload(rahul.c, f"{BASE}/bases/{handbook}/documents", "a.txt", ALPHA)
    assert r.status_code == 202, r.text
    r = await rahul.c.patch(f"{BASE}/bases/{handbook}", json={"name": "Staff handbook"})
    assert r.status_code == 200 and r.json()["name"] == "Staff handbook"
    assert r.json()["access"] == "manage"
    await _wait_jobs(kapp)
    docs = (await priya.c.get(f"{BASE}/bases/{handbook}/documents")).json()
    assert [d["status"] for d in docs] == ["ready"]
    # The upload lives under the collection's own account: its creator's.
    async with kapp.state.sessionmaker() as db:
        job = await db.scalar(select(IngestJob))
        assert (job.account_id, job.payer_id) == (priya.id, rahul.id)
    r = await rahul.c.delete(f"{BASE}/documents/{docs[0]['id']}")
    assert r.status_code == 204
    assert (await priya.c.get(f"{BASE}/bases/{handbook}/documents")).json() == []


async def test_personal_collection_editor(company, kapp):  # noqa: F811
    priya, rahul = company["priya"], company["rahul"]
    notes = (await _create(rahul, "Notes"))["id"]
    r = await _add_editor(rahul, notes, "priya@x.io")
    assert r.status_code == 200, r.text
    got = [(k["access"], k["owner_email"]) for k in await _listed(priya) if k["id"] == notes]
    assert got == [("edit", "rahul@x.io")]
    r = await _upload(priya.c, f"{BASE}/bases/{notes}/documents", "a.txt", ALPHA)
    assert r.status_code == 202, r.text
    # An editor of a personal collection doesn't delete it, name editors or share it.
    r = await priya.c.delete(f"{BASE}/bases/{notes}")
    assert (r.status_code, r.json()["detail"]) == (403, DELETE_ONLY)
    assert (await _add_editor(priya, notes, "sam@x.io")).status_code == 403
    assert (await priya.c.get(f"{BASE}/bases/{notes}/shares")).status_code == 403
    # Only someone in the owner's organisation can be named.
    r = await _add_editor(rahul, notes, "stranger@y.io")
    assert (r.status_code, r.json()["detail"]) == (400, "stranger@y.io isn't in Acme.")


async def test_delete_by_editor_or_admin_only(company):
    priya, rahul, sam = company["priya"], company["rahul"], company["sam"]
    first = (await _create(priya, "First", {"kind": "organisation"}))["id"]
    second = (await _create(rahul, "Second", {"kind": "organisation"}))["id"]
    assert (await _add_editor(priya, first, "rahul@x.io")).status_code == 200
    r = await sam.c.delete(f"{BASE}/bases/{first}")
    assert (r.status_code, r.json()["detail"]) == (403, DELETE_ONLY)
    assert (await rahul.c.delete(f"{BASE}/bases/{first}")).status_code == 204
    # Priya is an admin, not an editor of the second.
    assert (await priya.c.delete(f"{BASE}/bases/{second}")).status_code == 204
    assert await _listed(sam) == []


async def test_admin_outside_department_sees_no_documents(company, kapp):  # noqa: F811
    priya, rahul = company["priya"], company["rahul"]
    ops = await _department(kapp, priya, "Ops", [rahul])
    runbook = (await _create(rahul, "Runbook", {"kind": "department", "id": ops}))["id"]
    r = await _upload(rahul.c, f"{BASE}/bases/{runbook}/documents", "a.txt", ALPHA)
    assert r.status_code == 202
    await _wait_jobs(kapp)

    (entry,) = [k for k in await _listed(priya) if k["id"] == runbook]
    assert (entry["can_read"], entry["access"], entry["document_count"]) == (False, "manage", 1)
    assert entry["department"] == {"id": ops, "name": "Ops"}
    r = await priya.c.get(f"{BASE}/bases/{runbook}/documents")
    assert (r.status_code, r.json()["detail"]) == (404, GONE)
    r = await priya.c.post(f"{BASE}/bases/{runbook}/search", json={"query": "Alpha"})
    assert r.status_code == 404
    r = await priya.c.patch(f"{BASE}/bases/{runbook}", json={"name": "Renamed"})
    assert r.status_code == 404
    # The admin names editors (from Ops only).
    assert (await priya.c.get(f"{BASE}/bases/{runbook}/editors")).status_code == 200
    r = await _add_editor(priya, runbook, "sam@x.io")
    assert (r.status_code, r.json()["detail"]) == (400, "sam@x.io isn't in Ops.")

    # Rahul's agent is connected to it, and Priya is a co-editor of that agent: she sees the
    # collection's name in the checklist, not its documents.
    agent = (await rahul.c.post("/api/projects", json={})).json()["id"]
    r = await rahul.c.put(f"{BASE}/agents/{agent}/connections/{runbook}", json={"enabled": True})
    assert r.status_code == 200, r.text
    async with kapp.state.sessionmaker() as db:
        await shares.share(
            db, await db.get(User, rahul.id), "agent", agent, "person", priya.id, "edit"
        )
        await db.commit()
    own = (await rahul.c.get(f"{BASE}/agents/{agent}")).json()
    (mine,) = own["connected"]
    assert (mine["can_read"], len(mine["documents"])) == (True, 1)
    assert mine["group"] == "department"
    seen = (await priya.c.get(f"{BASE}/agents/{agent}")).json()
    (theirs,) = seen["connected"]
    assert (theirs["name"], theirs["can_read"], theirs["documents"]) == ("Runbook", False, [])
    assert seen["available"] == []


async def test_checklist_lists_attachable_collections(company):
    priya, rahul = company["priya"], company["rahul"]
    pitches = (await _create(priya, "Pitches", {"kind": "department", "id": company["sales"]}))[
        "id"
    ]
    handbook = (await _create(priya, "Handbook", {"kind": "organisation"}))["id"]
    mine = (await _create(rahul, "Mine"))["id"]
    agent = (await rahul.c.post("/api/projects", json={})).json()["id"]
    got = (await rahul.c.get(f"{BASE}/agents/{agent}")).json()["available"]
    assert [(k["id"], k["group"], k["department"]) for k in got] == [
        (mine, "personal", None),
        (handbook, "company", None),
        (pitches, "department", {"id": company["sales"], "name": "Sales"}),
    ]
    r = await rahul.c.put(f"{BASE}/agents/{agent}/connections/{pitches}", json={"enabled": True})
    assert r.status_code == 200
    # Sam can't read Sales' collection, so his agent can't connect to it.
    sam_agent = (await company["sam"].c.post("/api/projects", json={})).json()["id"]
    r = await company["sam"].c.put(
        f"{BASE}/agents/{sam_agent}/connections/{pitches}", json={"enabled": True}
    )
    assert (r.status_code, r.json()["detail"]) == (404, GONE)


async def test_other_org_gets_404(company, kapp):  # noqa: F811
    priya, stranger = company["priya"], company["stranger"]
    group = (await _create(priya, "Handbook", {"kind": "organisation"}))["id"]
    personal = (await _create(priya, "Mine"))["id"]
    for kb in (group, personal):
        r = await _upload(priya.c, f"{BASE}/bases/{kb}/documents", f"{kb}.txt", ALPHA)
        assert r.status_code == 202
    await _wait_jobs(kapp)
    async with kapp.state.sessionmaker() as db:
        doc_ids = list(await db.scalars(select(Document.id)))
    for kb in (group, personal):
        calls = [
            ("GET", f"{BASE}/bases/{kb}/documents", None),
            ("PATCH", f"{BASE}/bases/{kb}", {"name": "x"}),
            ("DELETE", f"{BASE}/bases/{kb}", None),
            ("POST", f"{BASE}/bases/{kb}/search", {"query": "alpha"}),
            ("DELETE", f"{BASE}/bases/{kb}/jobs/ijb_x", None),
            ("GET", f"{BASE}/bases/{kb}/editors", None),
            ("PUT", f"{BASE}/bases/{kb}/editors", {"email": "stranger@y.io"}),
            ("DELETE", f"{BASE}/bases/{kb}/editors/{priya.id}", None),
            ("GET", f"{BASE}/bases/{kb}/shares", None),
            ("PUT", f"{BASE}/bases/{kb}/shares", {"audience": "organisation"}),
            ("DELETE", f"{BASE}/bases/{kb}/shares/shr_x", None),
        ]
        for method, url, body in calls:
            r = await stranger.c.request(method, url, json=body)
            assert (r.status_code, r.json()["detail"]) == (404, GONE), (method, url)
        r = await _upload(stranger.c, f"{BASE}/bases/{kb}/documents", "b.txt", ALPHA)
        assert (r.status_code, r.json()["detail"]) == (404, GONE)
    for doc_id in doc_ids:
        r = await stranger.c.delete(f"{BASE}/documents/{doc_id}")
        # As for an id that doesn't exist: nothing tells the collection is there.
        assert (r.status_code, r.json()["detail"]) == (
            404,
            "That document isn't in your knowledge.",
        )
    r = await stranger.c.delete(f"{BASE}/documents/doc_missing")
    assert (r.status_code, r.json()["detail"]) == (404, "That document isn't in your knowledge.")
    agent = (await stranger.c.post("/api/projects", json={})).json()["id"]
    r = await stranger.c.put(f"{BASE}/agents/{agent}/connections/{group}", json={"enabled": True})
    assert (r.status_code, r.json()["detail"]) == (404, GONE)
    assert len(await _listed(priya)) == 2


async def test_editor_must_be_in_group(company):
    priya = company["priya"]
    pitches = (await _create(priya, "Pitches", {"kind": "department", "id": company["sales"]}))[
        "id"
    ]
    handbook = (await _create(priya, "Handbook", {"kind": "organisation"}))["id"]
    for email in ("sam@x.io", "stranger@y.io", "nobody@z.io"):
        r = await _add_editor(priya, pitches, email)
        assert (r.status_code, r.json()["detail"]) == (400, f"{email} isn't in Sales.")
    r = await _add_editor(priya, handbook, "stranger@y.io")
    assert (r.status_code, r.json()["detail"]) == (400, "stranger@y.io isn't in Acme.")
    assert (await _add_editor(priya, handbook, "sam@x.io")).status_code == 200
    assert (await _add_editor(priya, pitches, "rahul@x.io")).status_code == 200


async def test_editor_cap_and_last_editor(company, kapp):  # noqa: F811
    priya = company["priya"]
    handbook = (await _create(priya, "Handbook", {"kind": "organisation"}))["id"]
    emails = []
    async with kapp.state.sessionmaker() as db:
        admin = await db.get(User, priya.id)
        for i in range(10):
            u = User(email=f"p{i}@x.io", password_hash="x")
            db.add(u)
            await db.flush()
            await orgs.create_personal_org(db, u)
            invite = await orgs.invite(db, admin, u.email, "member")
            await orgs.accept(db, u, invite.id)
            emails.append(u.email)
        await db.commit()
    for email in emails[:9]:
        assert (await _add_editor(priya, handbook, email)).status_code == 200, email
    r = await _add_editor(priya, handbook, emails[9])
    assert (r.status_code, r.json()["detail"]) == (400, "A collection can have at most 10 editors.")
    # Naming someone again is not one more.
    assert (await _add_editor(priya, handbook, emails[0])).status_code == 200

    alone = (await _create(priya, "Alone", {"kind": "organisation"}))["id"]
    r = await priya.c.delete(f"{BASE}/bases/{alone}/editors/{priya.id}")
    assert (r.status_code, r.json()["detail"]) == (400, "A collection needs at least one editor.")
    editors = (await priya.c.get(f"{BASE}/bases/{handbook}/editors")).json()["editors"]
    other = next(e["user_id"] for e in editors if e["user_id"] != priya.id)
    assert (await priya.c.delete(f"{BASE}/bases/{handbook}/editors/{other}")).status_code == 204
    editors = (await priya.c.get(f"{BASE}/bases/{handbook}/editors")).json()["editors"]
    assert len(editors) == 9 and other not in {e["user_id"] for e in editors}


async def test_personal_share_to_department(company, kapp):  # noqa: F811
    priya, rahul, sam = company["priya"], company["rahul"], company["sam"]
    notes = (await _create(sam, "Sam notes"))["id"]
    r = await _upload(sam.c, f"{BASE}/bases/{notes}/documents", "a.txt", ALPHA)
    assert r.status_code == 202
    await _wait_jobs(kapp)
    await _no_floor(kapp)
    assert (await rahul.c.get(f"{BASE}/bases/{notes}/documents")).status_code == 404

    r = await sam.c.put(
        f"{BASE}/bases/{notes}/shares", json={"audience": {"department_id": company["sales"]}}
    )
    assert r.status_code == 200, r.text
    view = r.json()
    (share,) = view["shares"]
    assert (share["audience_kind"], share["name"], share["level"]) == (
        "department",
        "Sales",
        "use",
    )
    assert "knowledge" not in view and "ownDocuments" not in view
    assert view["audiences"][0]["kind"] == "organisation"
    assert (await sam.c.get(f"{BASE}/bases/{notes}/shares")).json() == view
    r = await sam.c.put(
        f"{BASE}/bases/{notes}/shares", json={"audience": "organisation", "level": "edit"}
    )
    assert r.status_code == 400

    got = [(k["group"], k["access"], k["owner_email"]) for k in await _listed(rahul)]
    assert got == [("personal", "use", "sam@x.io")]
    r = await rahul.c.post(f"{BASE}/bases/{notes}/search", json={"query": "Alpha plan"})
    assert r.status_code == 200 and r.json()["passages"]
    # Use only: Rahul doesn't change it.
    r = await rahul.c.patch(f"{BASE}/bases/{notes}", json={"name": "x"})
    assert (r.status_code, r.json()["detail"]) == (403, EDITORS_ONLY)

    r = await sam.c.delete(f"{BASE}/bases/{notes}/shares/{share['id']}")
    assert r.status_code == 204
    assert (await rahul.c.get(f"{BASE}/bases/{notes}/documents")).status_code == 404
    assert await _listed(rahul) == []
    assert [k["id"] for k in await _listed(priya)] == []

    # A group collection isn't shared this way.
    handbook = (await _create(priya, "Handbook", {"kind": "organisation"}))["id"]
    assert (await priya.c.get(f"{BASE}/bases/{handbook}/shares")).status_code == 404


async def test_upload_bills_uploader(company, kapp, monkeypatch):  # noqa: F811
    priya, rahul = company["priya"], company["rahul"]
    handbook = (await _create(priya, "Handbook", {"kind": "organisation"}))["id"]
    assert (await _add_editor(priya, handbook, "rahul@x.io")).status_code == 200
    r = await rahul.c.patch(f"{BASE}/bases/{handbook}", json={"graph_enabled": True})
    assert r.status_code == 200, r.text
    issued: list[str] = []
    real = jobs.issue_job_token

    async def stop_after_issue(app, account_id, job_id):
        issued.append(account_id)
        await real(app, account_id, job_id)
        raise RuntimeError("stop before any model call")

    monkeypatch.setattr(jobs, "issue_job_token", stop_after_issue)
    r = await _upload(rahul.c, f"{BASE}/bases/{handbook}/documents", "a.txt", ALPHA)
    assert r.status_code == 202, r.text
    await _wait_jobs(kapp)
    assert issued == [rahul.id]
    async with kapp.state.sessionmaker() as db:
        job = await db.scalar(select(IngestJob))
        assert (job.account_id, job.payer_id) == (priya.id, rahul.id)
        owners = list(await db.scalars(select(ModelToken.owner_id)))
        assert owners == [rahul.id]


async def test_department_with_collections_cannot_be_deleted(company, kapp):  # noqa: F811
    """A department that still has collections isn't deleted, even when their creator has left
    the organisation: nothing about its collections changes. Once they're deleted, it goes."""
    priya, rahul = company["priya"], company["rahul"]
    pitches = (await _create(rahul, "Pitches", {"kind": "department", "id": company["sales"]}))[
        "id"
    ]
    url = f"/api/organisation/departments/{company['sales']}"
    r = await priya.c.delete(url)
    assert (r.status_code, r.json()["detail"]) == (
        409,
        "This department still has collections. Delete them first.",
    )
    async with kapp.state.sessionmaker() as db:
        await orgs.remove_member(db, await db.get(User, priya.id), rahul.id)
        await db.commit()
    r = await priya.c.delete(url)
    assert (r.status_code, r.json()["detail"]) == (
        409,
        "This department still has collections. Delete them first.",
    )
    async with kapp.state.sessionmaker() as db:
        group = await db.get(KbGroup, pitches)
        assert group is not None and group.department_id == company["sales"]
    assert [k["id"] for k in await _listed(rahul)] == []
    assert [(k["id"], k["group"]) for k in await _listed(priya)] == [(pitches, "department")]
    assert (await priya.c.delete(f"{BASE}/bases/{pitches}")).status_code == 204
    assert (await priya.c.delete(url)).status_code == 204


async def test_leaving_a_department_drops_editor_rows(company, kapp):  # noqa: F811
    """Taken out of a department, an editor stops being one of its collections' editors at
    once: they don't count toward the last editor, and rejoining doesn't make them one."""
    priya, rahul = company["priya"], company["rahul"]
    pitches = (await _create(priya, "Pitches", {"kind": "department", "id": company["sales"]}))[
        "id"
    ]
    assert (await _add_editor(priya, pitches, "rahul@x.io")).status_code == 200
    r = await priya.c.put(
        f"/api/organisation/departments/{company['sales']}/members", json={"user_ids": [priya.id]}
    )
    assert r.status_code == 200, r.text
    r = await priya.c.delete(f"{BASE}/bases/{pitches}/editors/{priya.id}")
    assert (r.status_code, r.json()["detail"]) == (400, "A collection needs at least one editor.")
    r = await priya.c.put(
        f"/api/organisation/departments/{company['sales']}/members",
        json={"user_ids": [priya.id, rahul.id]},
    )
    assert r.status_code == 200, r.text
    (entry,) = [k for k in await _listed(rahul) if k["id"] == pitches]
    assert entry["access"] == "use"
    r = await rahul.c.patch(f"{BASE}/bases/{pitches}", json={"name": "x"})
    assert (r.status_code, r.json()["detail"]) == (403, EDITORS_ONLY)


async def test_stale_editor_rows_do_not_count(company, kapp):  # noqa: F811
    """An editor row of someone no longer in the group (left before rows were dropped) counts
    neither toward the cap nor as the collection's remaining editor."""
    priya, sam = company["priya"], company["sam"]
    pitches = (await _create(priya, "Pitches", {"kind": "department", "id": company["sales"]}))[
        "id"
    ]
    async with kapp.state.sessionmaker() as db:
        db.add(KbEditor(kb_id=pitches, user_id=sam.id, added_by=priya.id))  # Sam isn't in Sales
        await db.commit()
    editors = (await priya.c.get(f"{BASE}/bases/{pitches}/editors")).json()
    assert editors == {"editors": [{"user_id": priya.id, "email": "priya@x.io"}]}
    r = await priya.c.delete(f"{BASE}/bases/{pitches}/editors/{priya.id}")
    assert (r.status_code, r.json()["detail"]) == (400, "A collection needs at least one editor.")
    assert (await priya.c.delete(f"{BASE}/bases/{pitches}/editors/{sam.id}")).status_code == 204


async def test_ontology_draft_and_relabel_skip_collections_out_of_reach(company, kapp):  # noqa: F811
    """A group collection stays under its creator's account; once they leave its department
    they can't draft an ontology from it, and a relabel doesn't re-read its documents."""
    from types import SimpleNamespace

    from zerolag.knowledge import ontology_routes
    from zerolag.knowledge.models import KbSetting
    from zerolag.scoped import OwnerScope

    priya, rahul = company["priya"], company["rahul"]
    pitches = (await _create(rahul, "Pitches", {"kind": "department", "id": company["sales"]}))[
        "id"
    ]
    mine = (await _create(rahul, "Mine"))["id"]
    for kb in (pitches, mine):
        r = await _upload(rahul.c, f"{BASE}/bases/{kb}/documents", f"{kb}.txt", ALPHA)
        assert r.status_code == 202
    await _wait_jobs(kapp)
    async with kapp.state.sessionmaker() as db:
        for kb in (pitches, mine):
            db.add(KbSetting(kb_id=kb, graph_enabled=True))
        await db.commit()
    r = await priya.c.put(
        f"/api/organisation/departments/{company['sales']}/members", json={"user_ids": [priya.id]}
    )
    assert r.status_code == 200, r.text
    r = await rahul.c.post("/api/knowledge/ontology/draft", json={"kb_id": pitches})
    assert (r.status_code, r.json()["detail"]) == (404, GONE)
    async with kapp.state.sessionmaker() as db:
        queued, skipped = await ontology_routes._requeue(
            OwnerScope(db, rahul.id), SimpleNamespace(app=kapp), "Alpha"
        )
        touched = {q["document_id"] for q in queued + skipped}
        kbs = set(await db.scalars(select(Document.kb_id).where(Document.id.in_(touched))))
        await db.rollback()
    assert kbs == {mine}


async def test_ontology_views_skip_names_from_collections_out_of_reach(company, kapp):  # noqa: F811
    """Coverage and suggestions are the creator's account-wide views; once they leave a group
    collection's department, none of its entity names show there. Their own documents still do."""
    from zerolag_knowledge.models import AttrValue, Chunk, Entity, Mention

    priya, rahul = company["priya"], company["rahul"]
    pitches = (await _create(rahul, "Pitches", {"kind": "department", "id": company["sales"]}))[
        "id"
    ]
    mine = (await _create(rahul, "Mine"))["id"]
    for kb in (pitches, mine):
        r = await _upload(rahul.c, f"{BASE}/bases/{kb}/documents", f"{kb}.txt", ALPHA)
        assert r.status_code == 202
    await _wait_jobs(kapp)
    names = {pitches: "Hidden", mine: "Mine"}
    async with kapp.state.sessionmaker() as db:
        for kb, prefix in names.items():
            doc = await db.scalar(select(Document).where(Document.kb_id == kb))
            chunk = await db.scalar(select(Chunk.id).where(Chunk.document_id == doc.id))
            typed, thing = f"e_{prefix}_t", f"e_{prefix}_g"
            db.add_all(
                [
                    Entity(id=typed, account_id=rahul.id, type="Zorblax",
                           name=f"{prefix} Zorb", norm_name=f"{prefix} zorb"),
                    Entity(id=thing, account_id=rahul.id, type="Thing",
                           name=f"{prefix} Gadget", norm_name=f"{prefix} gadget"),
                ]
            )  # fmt: skip
            await db.flush()
            db.add_all(
                [
                    Mention(id=f"m_{typed}", account_id=rahul.id, entity_id=typed,
                            chunk_id=chunk, document_id=doc.id, name=f"{prefix} Zorb"),
                    Mention(id=f"m_{thing}", account_id=rahul.id, entity_id=thing,
                            chunk_id=chunk, document_id=doc.id, name=f"{prefix} Gadget"),
                    AttrValue(id=f"a_{thing}", entity_id=thing, name="original_type",
                              value="Gizmo", chunk_id=chunk, document_id=doc.id),
                ]
            )  # fmt: skip
            await db.flush()
            await jobs.record_suggestions(db, rahul.id, doc.id)
    r = await priya.c.put(
        f"/api/organisation/departments/{company['sales']}/members", json={"user_ids": [priya.id]}
    )
    assert r.status_code == 200, r.text

    r = await rahul.c.get("/api/knowledge/ontology")
    assert r.status_code == 200, r.text
    unmatched = {u["label"]: (u["count"], u["examples"]) for u in r.json()["coverage"]["unmatched"]}
    assert unmatched == {"Zorblax": (1, ["Mine Zorb"]), "Gizmo": (1, ["Mine Gadget"])}
    r = await rahul.c.get("/api/knowledge/ontology/suggestions")
    assert r.status_code == 200, r.text
    assert [(s["label"], s["count"], s["examples"]) for s in r.json()] == [
        ("Gizmo", 1, ["Mine Gadget"])
    ]


async def _planned_employee(app, owner: Person, bases: list[str]) -> str:
    from test_employees import _plan

    from zerolag.builder.models import PrdVersion, Project
    from zerolag.employees.identity import activate

    async with app.state.sessionmaker() as db:
        project = Project(owner_id=owner.id, title="Notes helper", prompt="", status="ready")
        db.add(project)
        await db.flush()
        db.add(
            PrdVersion(
                project_id=project.id,
                owner_id=owner.id,
                version=1,
                data={"template": "employee", "employee": _plan(knowledgeBases=bases)},
            )
        )
        await db.flush()
        await activate(db, project, 1)
        await db.commit()
        return project.id


async def test_employee_writes_only_where_its_owner_edits(company, kapp):  # noqa: F811
    from zerolag.employees import tools as et

    priya, rahul = company["priya"], company["rahul"]
    sales = {"kind": "department", "id": company["sales"]}
    pitches = (await _create(priya, "Pitches", sales))["id"]
    briefs = (await _create(priya, "Briefs", sales))["id"]
    leads = (await _create(rahul, "Leads", sales))["id"]
    pid = await _planned_employee(kapp, rahul, ["Pitches", "Briefs", "Leads"])

    async def write(base: str) -> tuple[str, str, str | None]:
        out = await et.write_document(
            kapp, owner_id=rahul.id, agent_id=pid, base=base, title="T", text="Some text."
        )
        assert out["ok"], out
        async with kapp.state.sessionmaker() as db:
            job = await db.scalar(select(IngestJob).order_by(IngestJob.created_at.desc()))
            return job.kb_id, job.account_id, job.payer_id

    # Named an editor of Priya's, he writes into it: stored under her account, paid by him.
    assert (await _add_editor(priya, pitches, "rahul@x.io")).status_code == 200
    assert await write("pitches") == (pitches, priya.id, rahul.id)
    assert (await write("Leads"))[0] == leads
    # He only reads Briefs: the write is refused, and no same-named collection of his own
    # appears to shadow it.
    out = await et.write_document(
        kapp, owner_id=rahul.id, agent_id=pid, base="briefs", title="T", text="Some text."
    )
    assert out == {"ok": False, "error": "You can't add documents to Briefs."}
    async with kapp.state.sessionmaker() as db:
        named = set(
            await db.scalars(select(KnowledgeBase.id).where(KnowledgeBase.name == "Briefs"))
        )
    assert named == {briefs}
    # Out of Sales, he writes into none of them, even the one he created.
    r = await priya.c.put(
        f"/api/organisation/departments/{company['sales']}/members", json={"user_ids": [priya.id]}
    )
    assert r.status_code == 200, r.text
    for base, kb in (("Pitches", pitches), ("Leads", leads)):
        kb_id, account, _ = await write(base)
        assert kb_id != kb and account == rahul.id


async def test_removed_member_loses_editor_rows(company, kapp):  # noqa: F811
    priya, rahul = company["priya"], company["rahul"]
    handbook = (await _create(priya, "Handbook", {"kind": "organisation"}))["id"]
    notes = (await _create(priya, "Notes"))["id"]
    theirs = (await _create(rahul, "Theirs", {"kind": "organisation"}))["id"]
    for kb in (handbook, notes):
        assert (await _add_editor(priya, kb, "rahul@x.io")).status_code == 200
    r = await priya.c.delete(f"/api/organisation/members/{rahul.id}")
    assert r.status_code == 204, r.text
    async with kapp.state.sessionmaker() as db:
        rows = set(await db.scalars(select(KbEditor.kb_id).where(KbEditor.user_id == rahul.id)))
    assert rows == set()
    # Their group collection stays with the company, without editors; an admin names new ones.
    (entry,) = [k for k in await _listed(company["sam"]) if k["id"] == theirs]
    assert entry["group"] == "company"
    assert (await priya.c.get(f"{BASE}/bases/{theirs}/editors")).json() == {"editors": []}
    assert (await _add_editor(priya, theirs, "sam@x.io")).status_code == 200


async def test_share_dialog_lists_narrower_knowledge(company, kapp):  # noqa: F811
    priya = company["priya"]
    pitches = (await _create(priya, "Pitches", {"kind": "department", "id": company["sales"]}))[
        "id"
    ]
    handbook = (await _create(priya, "Handbook", {"kind": "organisation"}))["id"]
    mine = (await _create(priya, "Mine"))["id"]
    employee = await _employee(kapp, priya.id)
    pid = employee.project_id
    async with kapp.state.sessionmaker() as db:
        for kb in (pitches, handbook, mine):
            db.add(AgentConnection(agent_id=pid, kb_id=kb, enabled=True))
        await db.commit()
    view = (await priya.c.get(f"/api/agents/{pid}/shares")).json()
    assert view["knowledge"] == ["Handbook", "Mine", "Pitches"]
    assert view["knowledgeLevels"] == [
        {"name": "Handbook", "group": "company", "department_id": None},
        {"name": "Mine", "group": "personal", "department_id": None},
        {"name": "Pitches", "group": "department", "department_id": company["sales"]},
    ]
