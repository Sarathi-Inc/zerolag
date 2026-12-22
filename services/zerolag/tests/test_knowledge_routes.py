import asyncio

import httpx
import pytest_asyncio
from sqlalchemy import select, update
from test_builder_loop import PW
from test_commit_before_response import ProbeOnResponse, _as, _signed_up

from zerolag.accounts.models import User
from zerolag.assistant.models import AssistantThread
from zerolag.builder.models import Project
from zerolag.employees.models import Employee
from zerolag.knowledge import jobs
from zerolag.knowledge.models import AgentConnection, IngestJob, KbSetting
from zerolag.proxy.metering import UsageEvent  # noqa: F401
from zerolag.proxy.tokens import ModelToken  # noqa: F401
from zerolag_knowledge.ingest.embed import FakeEmbedder
from zerolag_knowledge.models import Document, KnowledgeBase
from zerolag_knowledge.retrieve.rerank import PassThroughReranker

ALPHA = (
    "The Alpha plan costs 10 dollars a month and includes email support for every customer. " * 3
)
BETA = "The Beta rocket launches from Kourou in March and carries a heavy satellite payload. " * 3


@pytest_asyncio.fixture
async def kapp(app, kdb, settings, tmp_path):
    app.state.settings = settings.model_copy(update={"knowledge_dir": tmp_path / "k"})
    rt = jobs.runtime(app)
    rt.embedder, rt.reranker = FakeEmbedder(), PassThroughReranker()
    yield app
    await jobs.stop_jobs(app)


def _http(app) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


async def _user(app, email: str) -> httpx.AsyncClient:
    c = _http(app)
    r = await c.post("/api/auth/signup", json={"email": email, "password": PW})
    assert r.status_code == 201
    return c


async def _agent(c: httpx.AsyncClient) -> str:
    return (await c.post("/api/projects", json={})).json()["id"]


async def _wait_jobs(app) -> None:
    for _ in range(300):
        async with app.state.sessionmaker() as s:
            rows = (await s.scalars(select(IngestJob.status))).all()
        # "done" now lands with the document; the floor and pruning follow, so wait for idle too.
        if rows and all(r in ("done", "failed") for r in rows) and not jobs.runtime(app).running:
            return
        await asyncio.sleep(0.05)
    raise AssertionError("jobs did not finish")


async def _upload(c, url, name, body: str | bytes, ctype="text/plain"):
    data = body.encode() if isinstance(body, str) else body
    return await c.post(url, files=[("files", (name, data, ctype))])


async def _no_floor(app) -> None:
    # PassThroughReranker scores are RRF values; the calibrated floor is not what is tested here.
    async with app.state.sessionmaker() as s:
        await s.execute(update(KnowledgeBase).values(relevance_floor=None))
        await s.commit()


async def _company_kb(c, name="Docs") -> str:
    r = await c.post("/api/knowledge/bases", json={"name": name})
    assert r.status_code == 201
    return r.json()["id"]


async def test_owner_scoping_on_every_route(kapp) -> None:
    a, b = await _user(kapp, "a@example.com"), await _user(kapp, "b@example.com")
    try:
        kb = await _company_kb(a)
        agent_a = await _agent(a)
        assert (
            await _upload(a, f"/api/knowledge/bases/{kb}/documents", "a.txt", ALPHA)
        ).status_code == 202
        await _wait_jobs(kapp)
        async with kapp.state.sessionmaker() as s:
            doc_id = await s.scalar(select(Document.id))
        agent_b = await _agent(b)
        base = "/api/knowledge"
        calls = [
            ("GET", f"{base}/bases/{kb}/documents", None),
            ("PATCH", f"{base}/bases/{kb}", {"name": "x"}),
            ("DELETE", f"{base}/bases/{kb}", None),
            ("DELETE", f"{base}/documents/{doc_id}", None),
            ("GET", f"{base}/agents/{agent_a}", None),
            ("PUT", f"{base}/agents/{agent_a}/connections/{kb}", {"enabled": True}),
            ("PUT", f"{base}/agents/{agent_a}/documents/{doc_id}", {"enabled": False}),
            ("PUT", f"{base}/agents/{agent_b}/connections/{kb}", {"enabled": True}),
            ("PUT", f"{base}/agents/{agent_b}/documents/{doc_id}", {"enabled": False}),
            ("POST", f"{base}/agents/{agent_a}/search", {"query": "alpha"}),
        ]
        for method, url, body in calls:
            r = await b.request(method, url, json=body)
            assert r.status_code == 404, (method, url, r.status_code)
            assert r.json()["detail"] in (
                "That collection doesn't exist.",
                "That document isn't in your knowledge.",
                "Not found",  # another person's agent, as on every agent route
            )
            if f"/agents/{agent_a}" in url:
                assert r.json()["detail"] == "Not found"
        r = await b.post(f"{base}/bases/{kb}/documents", files=[("files", ("a.txt", b"x"))])
        assert r.status_code == 404
        r = await b.post(f"{base}/agents/{agent_a}/documents", files=[("files", ("a.txt", b"x"))])
        assert r.status_code == 404
        assert (await b.get(f"{base}/bases")).json() == []
        # Signed out: 401.
        async with _http(kapp) as anon:
            assert (await anon.get(f"{base}/bases")).status_code == 401
        # Nothing of A's changed.
        assert (await a.get(f"{base}/bases/{kb}/documents")).json()[0]["id"] == doc_id
    finally:
        await a.aclose()
        await b.aclose()


async def test_upload_enqueues_and_lists_status(kapp) -> None:
    c = await _user(kapp, "a@example.com")
    try:
        kb = await _company_kb(c)
        # The runner is stopped, so the job stays queued and shows with its file name.
        rt = jobs.runtime(kapp)
        rt.stopping = True
        r = await c.post(
            f"/api/knowledge/bases/{kb}/documents",
            files=[("files", ("one.txt", ALPHA.encode())), ("files", ("two.md", BETA.encode()))],
        )
        assert r.status_code == 202 and len(r.json()) == 2
        async with kapp.state.sessionmaker() as s:
            assert set(await s.scalars(select(IngestJob.status))) == {"queued"}
        rows = (await c.get(f"/api/knowledge/bases/{kb}/documents")).json()
        assert sorted(d["filename"] for d in rows) == ["one.txt", "two.md"]
        assert {d["status"] for d in rows} == {"queued"}
        rt.stopping = False
        jobs.kick(kapp)
        await _wait_jobs(kapp)
        rows = (await c.get(f"/api/knowledge/bases/{kb}/documents")).json()
        assert {d["status"] for d in rows} == {"ready"}
        assert all(d["quality"] == "ok" and "cost_usd" in d and d["created_at"] for d in rows)
        assert (await c.get("/api/knowledge/bases")).json()[0]["document_count"] == 2
    finally:
        await c.aclose()


async def test_upload_limits_and_filenames(kapp, monkeypatch) -> None:
    from zerolag.knowledge import routes

    c = await _user(kapp, "a@example.com")
    try:
        kb = await _company_kb(c)
        url = f"/api/knowledge/bases/{kb}/documents"
        jobs.runtime(kapp).stopping = True

        r = await _upload(c, url, "virus.exe", "x")
        assert (r.status_code, r.json()["detail"]) == (
            422,
            "Zerolag can't read this file type yet.",
        )

        monkeypatch.setattr(routes, "MAX_FILE_BYTES", 1000)
        r = await _upload(c, url, "big.txt", "x" * 1001)
        assert (r.status_code, r.json()["detail"]) == (413, "This file is larger than 50 MB.")
        # A rejected file queues nothing, even next to a good one.
        r = await c.post(
            url, files=[("files", ("ok.txt", b"hello")), ("files", ("big.txt", b"x" * 1001))]
        )
        assert r.status_code == 413
        async with kapp.state.sessionmaker() as s:
            assert (await s.scalars(select(IngestJob))).all() == []

        # Path traversal: only the basename survives, inside the job's own folder.
        r = await _upload(c, url, "../../../etc/evil.txt", "hello")
        assert r.status_code == 202 and r.json()[0]["filename"] == "evil.txt"
        files = [p for p in (kapp.state.settings.knowledge_dir).rglob("*") if p.is_file()]
        assert [p.name for p in files] == ["evil.txt"]
        assert (kapp.state.settings.knowledge_dir / "u").resolve() not in files
        assert not any(".incoming" in str(p) for p in files)

        # 200 documents, counting queued jobs.
        monkeypatch.setattr(routes, "MAX_DOCUMENTS", 2)
        assert (await _upload(c, url, "two.txt", "hello")).status_code == 202
        r = await _upload(c, url, "three.txt", "hello")
        assert (r.status_code, r.json()["detail"]) == (
            409,
            "This collection already has 200 documents.",
        )
        assert (await c.post(url, json={})).status_code == 415
    finally:
        await c.aclose()


async def test_checklist_toggles_change_scope_and_search(kapp) -> None:
    c = await _user(kapp, "a@example.com")
    try:
        agent = await _agent(c)
        kb = await _company_kb(c, "Plans")
        await _upload(c, f"/api/knowledge/bases/{kb}/documents", "alpha.txt", ALPHA)
        r = await _upload(c, f"/api/knowledge/agents/{agent}/documents", "beta.txt", BETA)
        assert r.status_code == 202
        await _wait_jobs(kapp)
        await _no_floor(kapp)

        sheet = (await c.get(f"/api/knowledge/agents/{agent}")).json()
        assert [d["filename"] for d in sheet["own"]["documents"]] == ["beta.txt"]
        assert sheet["own"]["documents"][0]["enabled"] is True
        assert sheet["connected"] == []
        assert [k["id"] for k in sheet["available"]] == [kb]
        v0 = sheet["scope_version"]

        search = f"/api/knowledge/agents/{agent}/search"
        r = (await c.post(search, json={"query": "Alpha plan price"})).json()
        assert {p["document"] for p in r["passages"]} == {"Beta"}  # alpha not connected yet

        r = await c.put(f"/api/knowledge/agents/{agent}/connections/{kb}", json={"enabled": True})
        assert r.status_code == 200
        v1 = r.json()["scope_version"]
        assert v1 != v0
        sheet = (await c.get(f"/api/knowledge/agents/{agent}")).json()
        assert sheet["available"] == [] and sheet["connected"][0]["enabled"] is True
        alpha_id = sheet["connected"][0]["documents"][0]["id"]
        found = (await c.post(search, json={"query": "Alpha plan price"})).json()
        assert not found["refused"]
        assert found["passages"][0]["document"] == "Alpha"
        assert set(found["passages"][0]) == {
            "n",
            "text",
            "document",
            "unit",
            "page",
            "effective_date",
        }

        r = await c.put(
            f"/api/knowledge/agents/{agent}/documents/{alpha_id}", json={"enabled": False}
        )
        assert r.json()["scope_version"] == v0  # back to beta alone
        found = (await c.post(search, json={"query": "Alpha plan price"})).json()
        assert "Alpha" not in {p["document"] for p in found["passages"]}
        sheet = (await c.get(f"/api/knowledge/agents/{agent}")).json()
        assert sheet["connected"][0]["documents"][0]["enabled"] is False

        await c.put(f"/api/knowledge/agents/{agent}/documents/{alpha_id}", json={"enabled": True})
        r = await c.put(f"/api/knowledge/agents/{agent}/connections/{kb}", json={"enabled": False})
        assert r.json()["scope_version"] == v0
        # Not JSON: refused (CSRF guard).
        r = await c.put(f"/api/knowledge/agents/{agent}/connections/{kb}", content=b"x")
        assert r.status_code == 415
    finally:
        await c.aclose()


async def test_deleting_a_company_kb_drops_it_from_the_agent(kapp) -> None:
    c = await _user(kapp, "a@example.com")
    try:
        agent = await _agent(c)
        kb = await _company_kb(c)
        await _upload(c, f"/api/knowledge/bases/{kb}/documents", "alpha.txt", ALPHA)
        await _wait_jobs(kapp)
        await _no_floor(kapp)
        await c.put(f"/api/knowledge/agents/{agent}/connections/{kb}", json={"enabled": True})
        search = f"/api/knowledge/agents/{agent}/search"
        assert (await c.post(search, json={"query": "Alpha plan"})).json()["passages"]

        assert (await c.delete(f"/api/knowledge/bases/{kb}")).status_code == 204
        sheet = (await c.get(f"/api/knowledge/agents/{agent}")).json()
        assert sheet["connected"] == [] and sheet["available"] == []
        found = (await c.post(search, json={"query": "Alpha plan"})).json()
        assert found == {
            "passages": [],
            "refused": True,
            "scope_version": found["scope_version"],
        }
        assert (await c.get("/api/knowledge/bases")).json() == []
    finally:
        await c.aclose()


async def test_patch_graph_setting_and_delete_document(kapp) -> None:
    c = await _user(kapp, "a@example.com")
    try:
        kb = await _company_kb(c)
        r = await c.patch(
            f"/api/knowledge/bases/{kb}", json={"name": "Renamed", "graph_enabled": True}
        )
        assert r.json()["name"] == "Renamed" and r.json()["graph_enabled"] is True
        async with kapp.state.sessionmaker() as s:
            assert await s.scalar(select(KbSetting.graph_enabled).where(KbSetting.kb_id == kb))
        r = await c.patch(f"/api/knowledge/bases/{kb}", json={"graph_enabled": False})
        assert r.json()["graph_enabled"] is False and r.json()["name"] == "Renamed"

        jobs.runtime(kapp).stopping = False
        await _upload(c, f"/api/knowledge/bases/{kb}/documents", "alpha.txt", ALPHA)
        await _wait_jobs(kapp)
        doc = (await c.get(f"/api/knowledge/bases/{kb}/documents")).json()[0]
        assert (await c.delete(f"/api/knowledge/documents/{doc['id']}")).status_code == 204
        assert (await c.get(f"/api/knowledge/bases/{kb}/documents")).json() == []
        assert (await c.delete(f"/api/knowledge/documents/{doc['id']}")).status_code == 404
    finally:
        await c.aclose()


async def test_agent_project_untouched_by_other_owner(kapp) -> None:
    # An agent's id is not enough: another owner cannot attach a company base to it.
    a, b = await _user(kapp, "a@example.com"), await _user(kapp, "b@example.com")
    try:
        agent_a = await _agent(a)
        kb_b = await _company_kb(b)
        r = await b.put(
            f"/api/knowledge/agents/{agent_a}/connections/{kb_b}", json={"enabled": True}
        )
        assert r.status_code == 404
        r = await a.put(
            f"/api/knowledge/agents/{agent_a}/connections/{kb_b}", json={"enabled": True}
        )
        assert r.status_code == 404
        async with kapp.state.sessionmaker() as s:
            assert await s.get(Project, agent_a) is not None
    finally:
        await a.aclose()
        await b.aclose()


async def test_writes_are_committed_before_the_response(kapp) -> None:
    probed = ProbeOnResponse(kapp)
    c = await _signed_up(probed)

    async def names(_: bytes) -> list[str]:
        async with _as(kapp, c) as raw:
            return [k["name"] for k in (await raw.get("/api/knowledge/bases")).json()]

    async def queued(_: bytes) -> int:
        async with kapp.state.sessionmaker() as s:
            return len((await s.scalars(select(IngestJob))).all())

    try:
        probed.arm("POST", "/api/knowledge/bases", names)
        r = await c.post("/api/knowledge/bases", json={"name": "Docs"})
        assert r.status_code == 201 and probed.result == ["Docs"]
        kb = r.json()["id"]
        jobs.runtime(kapp).stopping = True
        url = f"/api/knowledge/bases/{kb}/documents"
        probed.arm("POST", url, queued)
        assert (await _upload(c, url, "a.txt", ALPHA)).status_code == 202
        assert probed.result == 1
        probed.arm("PATCH", f"/api/knowledge/bases/{kb}", names)
        await c.patch(f"/api/knowledge/bases/{kb}", json={"name": "New"})
        assert probed.result == ["New"]
        probed.arm("DELETE", f"/api/knowledge/bases/{kb}", names)
        assert (await c.delete(f"/api/knowledge/bases/{kb}")).status_code == 204
        assert probed.result == []
    finally:
        await c.aclose()


async def test_oversized_request_is_refused_before_it_is_read(kapp) -> None:
    c = await _user(kapp, "a@example.com")
    try:
        kb = await _company_kb(c)
        agent = await _agent(c)
        for url in (
            f"/api/knowledge/bases/{kb}/documents",
            f"/api/knowledge/agents/{agent}/documents",
        ):
            r = await c.post(
                url,
                files=[("files", ("a.txt", b"x"))],
                headers={"content-length": str(20 * 50 * 1024 * 1024 + 1024 * 1024 + 1)},
            )
            assert (r.status_code, r.json()["detail"]) == (413, "This upload is too large.")
        assert not (kapp.state.settings.knowledge_dir / ".incoming").exists()
    finally:
        await c.aclose()


async def test_document_cap_is_atomic_and_reuploads_are_free(kapp, monkeypatch) -> None:
    from zerolag.knowledge import routes

    monkeypatch.setattr(routes, "MAX_DOCUMENTS", 3)
    c = await _user(kapp, "a@example.com")
    try:
        kb = await _company_kb(c)
        url = f"/api/knowledge/bases/{kb}/documents"
        jobs.runtime(kapp).stopping = True
        assert (await _upload(c, url, "one.txt", "hello")).status_code == 202
        assert (await _upload(c, url, "two.txt", "hello")).status_code == 202
        # Two uploads racing for the last place: exactly one gets it.
        results = await asyncio.gather(
            _upload(c, url, "three.txt", "hello"), _upload(c, url, "four.txt", "hello")
        )
        assert sorted(r.status_code for r in results) == [202, 409]
        # At the cap, a new version of a file already there is not one more document.
        assert (await _upload(c, url, "one.txt", "hello again")).status_code == 202
        assert (await _upload(c, url, "five.txt", "hello")).status_code == 409
        async with kapp.state.sessionmaker() as s:
            assert len((await s.scalars(select(IngestJob))).all()) == 4
    finally:
        await c.aclose()


async def test_try_it_uses_each_bases_own_floor(kapp) -> None:
    c = await _user(kapp, "a@example.com")
    try:
        agent = await _agent(c)
        kb1, kb2 = await _company_kb(c, "One"), await _company_kb(c, "Two")
        await _upload(c, f"/api/knowledge/bases/{kb1}/documents", "alpha.txt", ALPHA)
        await _upload(c, f"/api/knowledge/bases/{kb2}/documents", "beta.txt", BETA)
        await _wait_jobs(kapp)
        for kb in (kb1, kb2):
            await c.put(f"/api/knowledge/agents/{agent}/connections/{kb}", json={"enabled": True})
        search = f"/api/knowledge/agents/{agent}/search"

        async def floors(one, two):
            async with kapp.state.sessionmaker() as s:
                await s.execute(
                    update(KnowledgeBase).where(KnowledgeBase.id == kb1).values(relevance_floor=one)
                )
                await s.execute(
                    update(KnowledgeBase).where(KnowledgeBase.id == kb2).values(relevance_floor=two)
                )
                await s.commit()
            return (await c.post(search, json={"query": "Alpha plan Beta rocket"})).json()

        both = await floors(None, None)
        assert {p["document"] for p in both["passages"]} == {"Alpha", "Beta"}
        r = await floors(100.0, -3.0)  # One's floor is out of reach; Two's passage stays
        assert {p["document"] for p in r["passages"]} == {"Beta"} and not r["refused"]
        r = await floors(100.0, 100.0)
        assert r["passages"] == [] and r["refused"] is True
    finally:
        await c.aclose()


async def test_failed_job_shows_its_file_name(kapp) -> None:
    c = await _user(kapp, "a@example.com")
    try:
        kb = await _company_kb(c)
        async with kapp.state.sessionmaker() as s:
            owner = await s.scalar(select(KnowledgeBase.account_id))
            s.add(
                IngestJob(
                    account_id=owner,
                    kb_id=kb,
                    status="failed",
                    filename="broken.pdf",
                    error="This document couldn't be processed. Try again.",
                )
            )
            await s.commit()
        (row,) = (await c.get(f"/api/knowledge/bases/{kb}/documents")).json()
        assert row["filename"] == "broken.pdf" and row["status"] == "failed"
        assert row["error"].startswith("This document couldn't")
    finally:
        await c.aclose()


async def _add_failed(app, kb: str, filename: str, doc_id: str) -> None:
    async with app.state.sessionmaker() as s:
        s.add(
            Document(
                id=doc_id,
                kb_id=kb,
                title="T",
                filename=filename,
                mime="text/plain",
                sha256=f"sha-{doc_id}",
                size=1,
                status="failed",
                error="broken",
            )
        )
        await s.commit()


async def test_deleting_a_failed_reupload_keeps_the_good_version(kapp) -> None:
    c = await _user(kapp, "a@example.com")
    try:
        kb = await _company_kb(c)
        await _upload(c, f"/api/knowledge/bases/{kb}/documents", "alpha.txt", ALPHA)
        await _wait_jobs(kapp)
        await _add_failed(kapp, kb, "alpha.txt", "dfailed")
        rows = (await c.get(f"/api/knowledge/bases/{kb}/documents")).json()
        assert {r["status"] for r in rows} == {"ready", "failed"}
        assert (await c.delete("/api/knowledge/documents/dfailed")).status_code == 204
        (row,) = (await c.get(f"/api/knowledge/bases/{kb}/documents")).json()
        assert row["status"] == "ready" and row["filename"] == "alpha.txt"
        stored = list((kapp.state.settings.knowledge_dir).glob("*/*/*/alpha.txt"))
        assert len(stored) == 1  # the good version's original stays
    finally:
        await c.aclose()


async def test_deleting_the_current_version_removes_its_failed_uploads(kapp) -> None:
    c = await _user(kapp, "a@example.com")
    try:
        kb = await _company_kb(c)
        await _upload(c, f"/api/knowledge/bases/{kb}/documents", "alpha.txt", ALPHA)
        await _wait_jobs(kapp)
        await _add_failed(kapp, kb, "alpha.txt", "dfailed")
        good = next(
            r for r in (await c.get(f"/api/knowledge/bases/{kb}/documents")).json()
            if r["status"] == "ready"
        )  # fmt: skip
        assert (await c.delete(f"/api/knowledge/documents/{good['id']}")).status_code == 204
        assert (await c.get(f"/api/knowledge/bases/{kb}/documents")).json() == []
        assert not list((kapp.state.settings.knowledge_dir).glob("*/*/*/alpha.txt"))
    finally:
        await c.aclose()


async def test_list_reports_counts_and_connected_agents(kapp) -> None:
    c = await _user(kapp, "list@example.com")
    other = await _user(kapp, "list-other@example.com")
    try:
        kb = await _company_kb(c)
        empty = (await c.get("/api/knowledge/bases")).json()[0]
        assert empty["connected_agents"] == 0
        assert empty["read_by"] == []
        assert empty["indexed_count"] == 0 and empty["updated_at"] is None
        assert (
            await _upload(c, f"/api/knowledge/bases/{kb}/documents", "a.txt", ALPHA)
        ).status_code == 202
        await _wait_jobs(kapp)
        on, off = await _agent(c), await _agent(c)
        for agent, enabled in ((on, True), (off, False)):
            r = await c.put(
                f"/api/knowledge/agents/{agent}/connections/{kb}", json={"enabled": enabled}
            )
            assert r.status_code == 200
        row = (await c.get("/api/knowledge/bases")).json()[0]
        assert row["connected_agents"] == 1
        assert [r["agent_id"] for r in row["read_by"]] == [on]
        assert all(isinstance(r["name"], str) for r in row["read_by"])
        assert row["indexed_count"] == 1 and row["queued_count"] == 0
        assert row["document_count"] == 1 and row["updated_at"]
        assert (await other.get("/api/knowledge/bases")).json() == []
    finally:
        await c.aclose()
        await other.aclose()


async def test_read_by_names_an_employee_as_everywhere_else(kapp) -> None:
    """`read_by` uses the shared shown name: an AI employee by its chat title (as Connections'
    `used_by` and the employee routes do), another agent by its title."""
    c = await _user(kapp, "readers@example.com")
    try:
        kb = await _company_kb(c)
        async with kapp.state.sessionmaker() as s:
            owner = await s.scalar(select(User.id).where(User.email == "readers@example.com"))
            employee = Project(owner_id=owner, title="Project title", prompt="", status="ready")
            plain = Project(owner_id=owner, title="Another helper", prompt="", status="ready")
            s.add_all([employee, plain])
            await s.flush()
            thread = AssistantThread(owner_id=owner, title="Chat title", agent_id=employee.id)
            s.add(thread)
            await s.flush()
            s.add(
                Employee(
                    project_id=employee.id,
                    owner_id=owner,
                    prd_version=1,
                    chat_thread_id=thread.id,
                )
            )
            s.add_all(
                [AgentConnection(agent_id=p.id, kb_id=kb, enabled=True) for p in (employee, plain)]
            )
            employee_id, plain_id = employee.id, plain.id
            await s.commit()
        row = (await c.get("/api/knowledge/bases")).json()[0]
        assert row["read_by"] == [
            {"agent_id": plain_id, "name": "Another helper"},
            {"agent_id": employee_id, "name": "Chat title"},
        ]
    finally:
        await c.aclose()


async def test_kb_search_is_scoped_to_that_base_and_owner(kapp) -> None:
    a = await _user(kapp, "a@example.com")
    b = await _user(kapp, "b@example.com")
    try:
        kb1 = await _company_kb(a, "Plans")
        kb2 = await _company_kb(a, "Launches")
        await _upload(a, f"/api/knowledge/bases/{kb1}/documents", "alpha.txt", ALPHA)
        await _upload(a, f"/api/knowledge/bases/{kb2}/documents", "beta.txt", BETA)
        await _wait_jobs(kapp)
        await _no_floor(kapp)
        url = f"/api/knowledge/bases/{kb1}/search"
        found = (await a.post(url, json={"query": "Alpha plan price"})).json()
        assert not found["refused"]
        assert {p["document"] for p in found["passages"]} == {"Alpha"}
        assert set(found["passages"][0]) == {
            "n",
            "text",
            "document",
            "unit",
            "page",
            "effective_date",
        }
        empty = await _company_kb(a, "Empty")
        r = (await a.post(f"/api/knowledge/bases/{empty}/search", json={"query": "x"})).json()
        assert r["passages"] == [] and r["refused"] is True
        assert (await b.post(url, json={"query": "Alpha"})).status_code == 404
        assert (await a.post(url, content=b"x")).status_code == 415
    finally:
        await a.aclose()
        await b.aclose()


async def test_dismiss_failed_upload(kapp) -> None:
    a = await _user(kapp, "a@example.com")
    b = await _user(kapp, "b@example.com")
    try:
        kb = await _company_kb(a)
        async with kapp.state.sessionmaker() as s:
            owner = await s.scalar(select(KnowledgeBase.account_id))
            failed = IngestJob(
                account_id=owner, kb_id=kb, status="failed", filename="broken.pdf", error="No."
            )
            queued = IngestJob(account_id=owner, kb_id=kb, status="queued", filename="q.pdf")
            s.add_all([failed, queued])
            await s.commit()
            failed_id, queued_id = failed.id, queued.id
        base = f"/api/knowledge/bases/{kb}/jobs"
        assert (await b.delete(f"{base}/{failed_id}")).status_code == 404
        assert (await a.delete(f"{base}/{queued_id}")).status_code == 404
        assert (await a.delete(f"{base}/nope")).status_code == 404
        assert (await a.delete(f"{base}/{failed_id}")).status_code == 204
        rows = (await a.get(f"/api/knowledge/bases/{kb}/documents")).json()
        assert [r["filename"] for r in rows] == ["q.pdf"]
        assert (await a.delete(f"{base}/{failed_id}")).status_code == 404
    finally:
        await a.aclose()
        await b.aclose()


async def test_dismiss_failed_upload_in_the_agents_own_base(kapp) -> None:
    a = await _user(kapp, "a@example.com")
    b = await _user(kapp, "b@example.com")
    try:
        agent = await _agent(a)
        r = await _upload(a, f"/api/knowledge/agents/{agent}/documents", "a.txt", ALPHA)
        assert r.status_code in (200, 201, 202)
        await _wait_jobs(kapp)
        async with kapp.state.sessionmaker() as s:
            own = await s.scalar(select(KnowledgeBase).where(KnowledgeBase.level == "agent"))
            failed = IngestJob(
                account_id=own.account_id, kb_id=own.id, status="failed", filename="x.pdf"
            )
            s.add(failed)
            await s.commit()
            own_id, failed_id = own.id, failed.id
        url = f"/api/knowledge/bases/{own_id}/jobs/{failed_id}"
        assert (await b.delete(url)).status_code == 404
        assert (await a.delete(url)).status_code == 204
    finally:
        await a.aclose()
        await b.aclose()


async def test_ready_document_never_shows_beside_its_finishing_job(kapp, monkeypatch) -> None:
    c = await _user(kapp, "a@example.com")
    gate, reached = asyncio.Event(), asyncio.Event()

    async def slow(*args, **kwargs):
        reached.set()
        await gate.wait()

    monkeypatch.setattr(jobs, "recalibrate", slow)
    try:
        kb = await _company_kb(c)
        r = await _upload(c, f"/api/knowledge/bases/{kb}/documents", "a.txt", ALPHA)
        assert r.status_code in (200, 201, 202)
        await asyncio.wait_for(reached.wait(), 15)
        rows = (await c.get(f"/api/knowledge/bases/{kb}/documents")).json()
        assert [(x["filename"], x["status"]) for x in rows] == [("a.txt", "ready")]
        listing = (await c.get("/api/knowledge/bases")).json()
        assert listing[0]["queued_count"] == 0 and listing[0]["indexed_count"] == 1
    finally:
        gate.set()
        await _wait_jobs(kapp)
        await c.aclose()
