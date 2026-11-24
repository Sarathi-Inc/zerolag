"""Memory and knowledge from the API (#219): people see and control what agents remember
about them, admins see only counts; admins manage knowledge sources, everyone sees what
they may read; and nothing crosses a tenant."""

import hashlib

import pytest_asyncio

from .test_registry import as_role

MEMORY = {"allowed_categories": ["preference", "account"], "retention_days": 30}


def who(gw, name, *roles, **claims):
    return as_role(gw, *(roles or ("member",)), sub=name, preferred_username=name, **claims)


class FakeIngestion:
    """Records an upload as Ingestion does (the version), without starting a workflow."""

    def __init__(self, store):
        self.store, self.uploads = store, []

    async def upload(self, tenant_id, source_id, data, *, filename=None, media_type=None):
        self.uploads.append((tenant_id, source_id, data, filename, media_type))
        version, _ = await self.store.add_version(
            tenant_id, source_id, sha256=hashlib.sha256(data).hexdigest(),
            size_bytes=len(data), pipeline_version="test", media_type=media_type,
            filename=filename,
        )  # fmt: skip
        return version


@pytest_asyncio.fixture
async def gw(gateway):
    from agent_gateway.knowledge import Knowledge
    from agent_gateway.memory import Memories
    from platform_db.knowledge import KnowledgeStore
    from platform_db.memory import MemoryStore

    deleted = []

    async def delete(tenant_id, source_id):
        deleted.append((tenant_id, source_id))

    ingestion = FakeIngestion(KnowledgeStore(gateway["db"]))
    app = gateway["app"]
    app.state.memories = Memories(gateway["db"])
    app.state.knowledge = Knowledge(gateway["db"], ingestion=ingestion, delete=delete,
                                    max_bytes=1000)  # fmt: skip
    yield {**gateway, "memory": MemoryStore(gateway["db"]), "ingestion": ingestion,
           "deleted": deleted}  # fmt: skip


async def remember(gw, principal, content, *, agent="helper", category="preference",
                   tenant=None, pending=False):  # fmt: skip
    m = await gw["memory"].write(
        tenant or gw["acme"], principal_id=principal, agent_id=agent, category=category,
        content=content, needs_confirmation=pending, **MEMORY,
    )  # fmt: skip
    return m.id


# --- memories ----------------------------------------------------------------------------


async def test_a_person_sees_and_controls_only_their_own_memories(gw):
    c = gw["client"]
    mine = await remember(gw, "alice", "Prefers email over calls")
    pending = await remember(gw, "alice", "Account 4411", category="account", pending=True)
    other = await remember(gw, "bob", "Bob's secret preference")
    await remember(gw, "alice", "Globex alice", tenant=gw["globex"])

    listed = (await c.get("/v1/memories", headers=who(gw, "alice"))).json()["memories"]
    assert {m["id"] for m in listed} == {mine, pending}  # not bob's, not another tenant's
    assert {m["status"] for m in listed} == {"active", "pending_confirmation"}
    assert all(m["agent_id"] == "helper" for m in listed)

    done = await c.post(f"/v1/memories/{pending}/confirm", headers=who(gw, "alice"))
    assert done.status_code == 200 and done.json()["status"] == "active"
    fixed = await c.patch(f"/v1/memories/{mine}", headers=who(gw, "alice"),
                          json={"content": "Prefers email, never calls"})  # fmt: skip
    assert fixed.json()["content"] == "Prefers email, never calls"
    assert fixed.json()["source"] == "user" and fixed.json()["corrected_at"]

    # Bob's memory, to alice, doesn't exist: every route answers 404.
    for method, extra in (("post", "/confirm"), ("patch", ""), ("delete", "")):
        kwargs = {"json": {"content": "x"}} if method == "patch" else {}
        answer = await getattr(c, method)(f"/v1/memories/{other}{extra}",
                                          headers=who(gw, "alice"), **kwargs)  # fmt: skip
        assert answer.status_code == 404, (method, answer.text)
    assert (await c.delete("/v1/memories/not-a-uuid", headers=who(gw, "alice"))).status_code == 404
    bobs = (await c.get("/v1/memories", headers=who(gw, "bob"))).json()["memories"]
    assert [m["content"] for m in bobs] == ["Bob's secret preference"]  # untouched

    bad = await c.patch(f"/v1/memories/{mine}", headers=who(gw, "alice"), json={"content": " "})
    assert bad.status_code == 422


async def test_forgetting_one_agent_or_everything(gw):
    c = gw["client"]
    await remember(gw, "alice", "a", agent="helper")
    await remember(gw, "alice", "b", agent="billing")
    await remember(gw, "bob", "c", agent="helper")
    one = await c.delete("/v1/memories?agent=helper", headers=who(gw, "alice"))
    assert one.json() == {"deleted": 1}
    left = (await c.get("/v1/memories", headers=who(gw, "alice"))).json()["memories"]
    assert [m["agent_id"] for m in left] == ["billing"]
    assert (await c.delete("/v1/memories", headers=who(gw, "alice"))).json() == {"deleted": 1}
    bobs = (await c.get("/v1/memories", headers=who(gw, "bob"))).json()["memories"]
    assert len(bobs) == 1  # only alice's went


async def test_admins_see_counts_never_content(gw):
    c = gw["client"]
    await remember(gw, "alice", "Prefers email")
    await remember(gw, "bob", "Prefers calls")
    await remember(gw, "bob", "Account 9", category="account", pending=True)
    await remember(gw, "zed", "Globex", tenant=gw["globex"])
    assert (await c.get("/v1/memories/summary", headers=who(gw, "bob"))).status_code == 403
    answer = await c.get("/v1/memories/summary", headers=who(gw, "carol", "admin"))
    assert answer.status_code == 200
    assert answer.json()["summary"] == [
        {"agent_id": "helper", "category": "account", "status": "pending_confirmation",
         "memories": 1, "people": 1},
        {"agent_id": "helper", "category": "preference", "status": "active",
         "memories": 2, "people": 2},
    ]  # fmt: skip
    for secret in ("Prefers", "Account 9", "alice", "bob", "Globex"):
        assert secret not in answer.text


# --- knowledge ---------------------------------------------------------------------------


async def source(gw, name="Policies", *, by="carol", **body):
    made = await gw["client"].post(
        "/v1/knowledge/sources", headers=who(gw, by, "admin", "member"),
        json={"name": name, "everyone": True, **body},
    )  # fmt: skip
    assert made.status_code == 201, made.text
    return made.json()


async def test_admins_make_sources_and_upload_documents(gw):
    c = gw["client"]
    made = await source(gw, key="policies")
    assert made["everyone"] and made["versions"] == [] and made["key"] == "policies"
    upload = await c.post(
        f"/v1/knowledge/sources/{made['id']}/documents?filename=../../etc/Refunds.txt",
        headers={**who(gw, "carol", "admin"), "content-type": "text/plain; charset=utf-8"},
        content=b"Refunds within 30 days.",
    )
    assert upload.status_code == 202, upload.text
    body = upload.json()
    assert body["version"] == 1 and body["status"] == "queued"
    assert body["filename"] == "Refunds.txt"  # never a path
    [(tenant, source_id, data, _, media)] = gw["ingestion"].uploads
    assert (tenant, source_id, media) == (gw["acme"], made["id"], "text/plain")
    assert data == b"Refunds within 30 days."
    seen = await c.get(f"/v1/knowledge/sources/{made['id']}", headers=who(gw, "alice"))
    assert [v["version"] for v in seen.json()["versions"]] == [1]  # everyone may read it
    taken = await c.post("/v1/knowledge/sources", headers=who(gw, "carol", "admin"),
                         json={"name": "Again", "key": "policies", "everyone": True})  # fmt: skip
    assert taken.status_code == 409


async def test_only_owners_and_admins_manage_sources(gw):
    c = gw["client"]
    made = await source(gw)
    member = who(gw, "alice")
    for method, path, kwargs in (
        ("post", "/v1/knowledge/sources", {"json": {"name": "x", "everyone": True}}),
        ("put", f"/v1/knowledge/sources/{made['id']}/access", {"json": {"everyone": True}}),
        ("post", f"/v1/knowledge/sources/{made['id']}/documents",
         {"content": b"x", "headers": {**member, "content-type": "text/plain"}}),
        ("delete", f"/v1/knowledge/sources/{made['id']}", {}),
    ):  # fmt: skip
        kwargs.setdefault("headers", member)
        answer = await getattr(c, method)(path, **kwargs)
        assert answer.status_code == 403, (method, path, answer.text)


async def test_people_see_only_the_sources_they_may_read(gw):
    c = gw["client"]
    everyone = await source(gw, "Handbook")
    only_dave = await source(gw, "Payroll", everyone=False, readers=["dave"])
    await source(gw, "Globex docs", by="zed")  # acme's admin carol made these...
    globex = await c.post("/v1/knowledge/sources",
                          headers=who(gw, "zed", "admin", organization=["globex"]),
                          json={"name": "Globex only", "everyone": True})  # fmt: skip
    names = lambda r: sorted(s["name"] for s in r.json()["sources"])  # noqa: E731
    alice = await c.get("/v1/knowledge/sources", headers=who(gw, "alice"))
    assert names(alice) == ["Globex docs", "Handbook"]
    dave = await c.get("/v1/knowledge/sources", headers=who(gw, "dave"))
    assert names(dave) == ["Globex docs", "Handbook", "Payroll"]
    admin = await c.get("/v1/knowledge/sources", headers=who(gw, "carol", "admin"))
    assert "Payroll" in names(admin) and "Globex only" not in names(admin)
    hidden = await c.get(f"/v1/knowledge/sources/{only_dave['id']}", headers=who(gw, "alice"))
    assert hidden.status_code == 404  # not even that it exists
    other_tenant = await c.get(f"/v1/knowledge/sources/{globex.json()['id']}",
                               headers=who(gw, "carol", "admin"))  # fmt: skip
    assert other_tenant.status_code == 404
    assert everyone["readers"] == [] and only_dave["readers"] == ["dave"]


async def test_access_changes_and_needs_someone(gw):
    c = gw["client"]
    made = await source(gw)
    changed = await c.put(f"/v1/knowledge/sources/{made['id']}/access",
                          headers=who(gw, "carol", "admin"),
                          json={"everyone": False, "readers": ["dave"]})  # fmt: skip
    assert changed.json()["everyone"] is False and changed.json()["readers"] == ["dave"]
    assert (await c.get(f"/v1/knowledge/sources/{made['id']}", headers=who(gw, "alice"))
            ).status_code == 404  # fmt: skip
    for body in ({"everyone": False, "readers": []}, {"everyone": False, "readers": ["*"]}):
        refused = await c.put(f"/v1/knowledge/sources/{made['id']}/access",
                              headers=who(gw, "carol", "admin"), json=body)  # fmt: skip
        assert refused.status_code == 422


async def test_uploads_are_checked_before_ingestion(gw):
    c = gw["client"]
    made = await source(gw)
    url = f"/v1/knowledge/sources/{made['id']}/documents"
    admin = who(gw, "carol", "admin")
    for content, media, status in (
        (b"x" * 1001, "text/plain", 413),  # over the limit
        (b"", "text/plain", 422),
        (b"MZ\x90\x00", "application/x-msdownload", 415),  # not a document
        (b"x", None, 415),
    ):
        headers = {**admin, **({"content-type": media} if media else {})}
        answer = await c.post(url, headers=headers, content=content)
        assert answer.status_code == status, (media, answer.text)
    assert gw["ingestion"].uploads == []


async def test_deleting_a_source_stops_serving_it_at_once(gw):
    c = gw["client"]
    made = await source(gw)
    gone = await c.delete(f"/v1/knowledge/sources/{made['id']}", headers=who(gw, "carol", "admin"))
    assert gone.status_code == 202 and gone.json()["status"] == "deleting"
    assert gw["deleted"] == [(gw["acme"], made["id"])]
    listed = await c.get("/v1/knowledge/sources", headers=who(gw, "carol", "admin"))
    assert listed.json()["sources"] == []
    again = await c.delete(f"/v1/knowledge/sources/{made['id']}", headers=who(gw, "carol", "admin"))
    assert again.status_code == 404
    async with gw["db"].tenant(gw["acme"]) as conn:
        status = await conn.fetchval(
            "SELECT status FROM knowledge_sources WHERE id = $1::uuid", made["id"]
        )
    assert status == "deleting"  # retrieval only serves 'active' sources


async def test_without_them_set_up_the_routes_say_so(gateway):
    for path in ("/v1/memories", "/v1/knowledge/sources"):
        answered = await gateway["client"].get(path, headers=as_role(gateway, "member"))
        assert answered.status_code == 503
