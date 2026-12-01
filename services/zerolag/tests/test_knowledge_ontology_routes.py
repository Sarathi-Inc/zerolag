import json
from datetime import UTC, datetime
from types import SimpleNamespace

from sqlalchemy import select
from test_knowledge_routes import (  # noqa: F401
    ALPHA,
    _company_kb,
    _user,
    _wait_jobs,
    kapp,
)

from zerolag.ids import new_id
from zerolag.knowledge import jobs, ontology_routes
from zerolag.knowledge.models import (
    AccountOntology,
    IngestJob,
    KbSetting,
    OntologySuggestion,
)
from zerolag_knowledge.llm import FakeLLM
from zerolag_knowledge.models import Chunk, Document, KnowledgeBase

B = "/api/knowledge/ontology"

YAML = """
entity_types:
  Vehicle:
    description: A truck or van.
relation_types:
  drives:
    source: Person
    target: Vehicle
"""
YAML_WITH_BASE = YAML.replace("entity_types:\n", "entity_types:\n  Person:\n    description: x\n")

OWL = """<?xml version="1.0"?>
<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"
         xmlns:owl="http://www.w3.org/2002/07/owl#"
         xmlns:rdfs="http://www.w3.org/2000/01/rdf-schema#"
         xml:base="http://example.com/o">
  <owl:Class rdf:about="http://example.com/o#Warehouse"><rdfs:label>Warehouse</rdfs:label></owl:Class>
</rdf:RDF>"""


def _file(name: str, body: str):
    return {"file": (name, body.encode())}


async def test_upload_yaml_and_owl_then_activate(kapp) -> None:  # noqa: F811
    c = await _user(kapp, "a@example.com")
    try:
        r = await c.post(f"{B}/upload", files=_file("o.yaml", YAML_WITH_BASE))
        assert r.status_code == 201, r.text
        v1 = r.json()["version"]
        assert r.json()["active"] is False
        r = await c.post(f"{B}/upload", files=_file("o.owl", OWL))
        assert r.status_code == 201, r.text
        v2 = r.json()["version"]
        assert v1 != v2
        got = (await c.get(B)).json()
        assert got["active_version"] is None
        assert {v["version"] for v in got["versions"]} >= {v1, v2}
        assert not any(v["active"] for v in got["versions"] if not v.get("base"))
        r = await c.post(f"{B}/activate", json={"version": v1})
        assert r.json() == {"active_version": v1}
        got = (await c.get(B)).json()
        assert got["active_version"] == v1
        assert "Vehicle" in {t["name"] for t in got["ontology"]["entity_types"]}
        assert [v["version"] for v in got["versions"] if v["active"]] == [v1]
        # Unknown version, bad type, bad content.
        assert (await c.post(f"{B}/activate", json={"version": "nope"})).status_code == 404
        assert (await c.post(f"{B}/upload", files=_file("o.txt", "x"))).status_code == 422
        r = await c.post(f"{B}/upload", files=_file("o.yaml", "entity_types: [1]"))
        assert r.status_code == 422 and "mapping" in r.json()["detail"]
    finally:
        await c.aclose()


async def test_upload_too_large_refused_early(kapp) -> None:  # noqa: F811
    c = await _user(kapp, "a@example.com")
    try:
        big = "a" * (6 * 1024 * 1024)
        r = await c.post(f"{B}/upload", files=_file("o.yaml", big))
        assert r.status_code == 413
        r = await c.post(f"{B}/upload", json={})
        assert r.status_code == 415
    finally:
        await c.aclose()


async def _pages(app, kb_id: str, n_pages: int) -> tuple[str, list[str]]:
    """An indexed document with one chunk per page; returns (document id, chunk ids by page)."""
    async with app.state.sessionmaker() as s:
        doc = Document(
            id=new_id("doc"),
            kb_id=kb_id,
            title="d",
            filename="d.pdf",
            mime="application/pdf",
            sha256="x" * 64,
            size=1,
            status="indexed",
            quality="ok",
            version=1,
        )
        s.add(doc)
        await s.flush()
        ids = []
        for p in range(1, n_pages + 1):
            ch = Chunk(
                id=new_id("chk"),
                document_id=doc.id,
                kb_id=kb_id,
                ordinal=p,
                text=f"Page {p} describes the Vehicle fleet. " * (p + 1),
                unit_kind="page",
                page=p,
                tokens=10,
            )
            s.add(ch)
            await s.flush()
            ids.append(ch.id)
        await s.commit()
        return doc.id, ids


DRAFT_REPLY = json.dumps(
    {
        "entity_types": [
            {"name": "Vehicle", "description": "A truck.", "examples": ["Vehicle fleet"]}
        ],
        "relation_types": [{"name": "drives", "source": "Person", "target": "Vehicle"}],
    }
)


async def test_draft_uses_body_pages_and_is_not_active(kapp, monkeypatch) -> None:  # noqa: F811
    c = await _user(kapp, "a@example.com")
    try:
        kb = await _company_kb(c)
        doc_id, ids = await _pages(kapp, kb, 8)
        llm = FakeLLM(reply=DRAFT_REPLY)
        made: list[dict] = []

        def make(**kw):
            made.append(kw)
            return llm

        monkeypatch.setattr(jobs, "LLM", make)
        r = await c.post(f"{B}/draft", json={"kb_id": kb})
        assert r.status_code == 200, r.text
        out = r.json()
        # First two and last two pages are skipped; the rest are used.
        assert out["sources"] == [
            {"document_id": doc_id, "chunk_ids": out["sources"][0]["chunk_ids"]}
        ]
        assert set(out["sources"][0]["chunk_ids"]) == set(ids[2:6])
        sent = llm.calls[0]["messages"][0]["content"]
        assert "Page 3 describes" in sent and "Page 1 describes" not in sent
        assert "Page 8 describes" not in sent and "Page 7 describes" not in sent
        assert llm.calls[0]["model"].endswith("claude-sonnet-5-5")
        assert out["active"] is False
        async with kapp.state.sessionmaker() as s:
            assert await s.scalar(select(AccountOntology)) is None
        got = (await c.get(B)).json()
        assert out["version"] in {v["version"] for v in got["versions"]}
        assert got["active_version"] is None
        # The job token is revoked.
        from zerolag.proxy.tokens import ModelToken

        async with kapp.state.sessionmaker() as s:
            tokens = (
                await s.scalars(select(ModelToken).where(ModelToken.purpose == "knowledge"))
            ).all()
        assert tokens and all(t.revoked_at is not None for t in tokens)
        assert made[0]["token"]
        # Short documents are used whole; only a knowledge base with no text is refused.
        short = await _company_kb(c, "Short")
        _, short_ids = await _pages(kapp, short, 3)
        r = await c.post(f"{B}/draft", json={"kb_id": short})
        assert r.status_code == 200 and set(r.json()["sources"][0]["chunk_ids"]) == set(short_ids)
        empty = await _company_kb(c, "Empty")
        r = await c.post(f"{B}/draft", json={"kb_id": empty})
        assert r.status_code == 422 and "no text" in r.json()["detail"]
    finally:
        await c.aclose()


def test_pick_samples_limits() -> None:
    def chunk(i, page, n):
        return SimpleNamespace(id=f"c{i}", page=page, ordinal=i, text="x" * n)

    docs = {f"d{k}": [chunk(k * 100 + p, p, 4000) for p in range(1, 9)] for k in range(7)}
    picked = ontology_routes.pick_samples(docs)
    assert len(picked) == 5
    for _, ids, text in picked:
        assert len(text) <= ontology_routes.DRAFT_CHARS_PER_DOCUMENT + 4
        assert all(int(i[1:]) % 100 not in (1, 2, 7, 8) for i in ids)


async def test_other_account_cannot_draft_or_review(kapp) -> None:  # noqa: F811
    a, b = await _user(kapp, "a@example.com"), await _user(kapp, "b@example.com")
    try:
        kb = await _company_kb(a)
        assert (await b.post(f"{B}/draft", json={"kb_id": kb})).status_code == 404
        v = (await a.post(f"{B}/upload", files=_file("o.yaml", YAML_WITH_BASE))).json()["version"]
        assert (await b.post(f"{B}/activate", json={"version": v})).status_code == 404
        sid = await _suggest(kapp, a, "Vehicle")
        assert (await b.get(f"{B}/suggestions")).json() == []
        r = await b.post(f"{B}/suggestions/{sid}", json={"action": "reject"})
        assert r.status_code == 404
        assert (await a.get(f"{B}/suggestions")).json()[0]["status"] == "open"
        assert (await b.get(B)).json()["versions"][-1].get("base") is True
        assert len((await b.get(B)).json()["versions"]) == 1
    finally:
        await a.aclose()
        await b.aclose()


async def _suggest(app, c, label, kind="type") -> str:
    me = (await c.get("/api/auth/me")).json()
    async with app.state.sessionmaker() as s:
        row = OntologySuggestion(
            account_id=me["id"], kind=kind, label=label, count=3, examples=["Truck One"]
        )
        s.add(row)
        await s.commit()
        return row.id


async def test_accept_extends_activates_and_requeues_only_affected(kapp) -> None:  # noqa: F811
    c = await _user(kapp, "a@example.com")
    try:
        me = (await c.get("/api/auth/me")).json()
        owner = me["id"]
        graph_kb = await _company_kb(c, "Graph")
        plain_kb = await _company_kb(c, "Plain")
        async with kapp.state.sessionmaker() as s:
            s.add(KbSetting(kb_id=graph_kb, graph_enabled=True))
            await s.commit()
        rt = jobs.runtime(kapp)
        rt.stopping = True  # queued jobs stay queued
        names = {}
        for kb, name, body in [
            (graph_kb, "fleet.txt", "The Vehicle fleet leaves at dawn. " * 4),
            (graph_kb, "kept.txt", "The Vehicle depot reopens on Monday. " * 4),
            (graph_kb, "other.txt", "Quarterly budget numbers are due. " * 4),
            (plain_kb, "plain.txt", "The Vehicle pool is shared. " * 4),
        ]:
            async with kapp.state.sessionmaker() as s:
                d = Document(
                    id=new_id("doc"),
                    kb_id=kb,
                    title=name,
                    filename=name,
                    mime="text/plain",
                    sha256=name.ljust(64, "0"),
                    size=1,
                    status="indexed",
                    quality="ok",
                    version=1,
                )
                s.add(d)
                await s.flush()
                s.add(
                    Chunk(
                        id=new_id("chk"),
                        document_id=d.id,
                        kb_id=kb,
                        ordinal=0,
                        text=body,
                        unit_kind="section",
                        tokens=5,
                    )
                )
                await s.commit()
                names[name] = d.id
        # Only fleet.txt still has its upload on disk (kept after its job finished).
        stored = jobs.job_dir(kapp.state.settings, owner, graph_kb, "old") / "fleet.txt"
        stored.parent.mkdir(parents=True)
        stored.write_text("The Vehicle fleet leaves at dawn.")
        async with kapp.state.sessionmaker() as s:
            s.add(
                IngestJob(
                    id="old",
                    account_id=owner,
                    kb_id=graph_kb,
                    document_id=names["fleet.txt"],
                    filename="fleet.txt",
                    status="done",
                    finished_at=datetime.now(UTC),
                )
            )
            await s.commit()

        sid = await _suggest(kapp, c, "Vehicle")
        r = await c.post(f"{B}/suggestions/{sid}", json={"action": "accept"})
        assert r.status_code == 200, r.text
        out = r.json()
        assert out["suggestion"]["status"] == "accepted"
        assert [q["filename"] for q in out["requeued"]] == ["fleet.txt"]
        assert [q["filename"] for q in out["not_requeued"]] == ["kept.txt"]
        assert "can't be read again" in out["message"]
        got = (await c.get(B)).json()
        assert got["active_version"] == out["version"]
        assert "Vehicle" in {t["name"] for t in got["ontology"]["entity_types"]}
        assert got["ontology"]["parent"] is not None
        async with kapp.state.sessionmaker() as s:
            queued = (await s.scalars(select(IngestJob))).all()
        assert [(j.kb_id, j.filename, j.status) for j in queued if j.status == "queued"] == [
            (graph_kb, "fleet.txt", "queued")
        ]
        async with kapp.state.sessionmaker() as s:
            fleet = await s.get(Document, names["fleet.txt"])
        assert fleet.sha256.startswith("reextract-")
        # A second accept of the same suggestion is refused; the next jobs extract with the
        # new version.
        assert (
            await c.post(f"{B}/suggestions/{sid}", json={"action": "accept"})
        ).status_code == 409
        again = await _suggest(kapp, c, "Vehicle")
        r = await c.post(f"{B}/suggestions/{again}", json={"action": "accept"})
        assert r.status_code == 422 and "already" in r.json()["detail"]
    finally:
        rt.stopping = False
        await c.aclose()


async def test_reject_and_relation_needs_its_ends(kapp) -> None:  # noqa: F811
    c = await _user(kapp, "a@example.com")
    try:
        sid = await _suggest(kapp, c, "Vehicle")
        r = await c.post(f"{B}/suggestions/{sid}", json={"action": "reject"})
        assert r.json()["suggestion"]["status"] == "rejected"
        assert (
            await c.post(f"{B}/suggestions/{sid}", json={"action": "reject"})
        ).status_code == 409
        assert (await c.get(B)).json()["active_version"] is None
        rid = await _suggest(kapp, c, "works for", kind="relation")
        r = await c.post(f"{B}/suggestions/{rid}", json={"action": "accept"})
        assert r.status_code == 422 and "two entity types" in r.json()["detail"]
        r = await c.post(
            f"{B}/suggestions/{rid}",
            json={"action": "accept", "source": "Person", "target": "Organisation"},
        )
        assert r.status_code == 200, r.text
        names = {x["name"] for x in (await c.get(B)).json()["ontology"]["relation_types"]}
        assert "works_for" in names
    finally:
        await c.aclose()


async def test_new_jobs_extract_with_the_active_ontology(kapp, monkeypatch) -> None:  # noqa: F811
    c = await _user(kapp, "a@example.com")
    try:
        v = (await c.post(f"{B}/upload", files=_file("o.yaml", YAML_WITH_BASE))).json()["version"]
        await c.post(f"{B}/activate", json={"version": v})
        kb = await _company_kb(c)
        await c.patch(f"/api/knowledge/bases/{kb}", json={"graph_enabled": True})
        seen = []
        real = jobs.pipeline.ingest

        async def spy(session, kb_id, path, **kw):
            seen.append(kw.get("ontology"))
            return await real(session, kb_id, path, **kw)

        monkeypatch.setattr(jobs.pipeline, "ingest", spy)
        monkeypatch.setattr(
            jobs, "LLM", lambda **kw: FakeLLM(reply=json.dumps({"mentions": [], "facts": []}))
        )
        r = await c.post(
            f"/api/knowledge/bases/{kb}/documents", files=[("files", ("a.txt", ALPHA.encode()))]
        )
        assert r.status_code == 202
        await _wait_jobs(kapp)
        assert seen and seen[0].version == v
        assert (await _kb_count(kapp)) == 1
    finally:
        await c.aclose()


async def _kb_count(app) -> int:
    async with app.state.sessionmaker() as s:
        return len((await s.scalars(select(KnowledgeBase.id))).all())


async def test_originals_kept_and_reextraction_replaces_the_document(kapp, monkeypatch) -> None:  # noqa: F811
    c = await _user(kapp, "a@example.com")
    try:
        owner = (await c.get("/api/auth/me")).json()["id"]
        kb = await _company_kb(c)
        await c.patch(f"/api/knowledge/bases/{kb}", json={"graph_enabled": True})
        reply = json.dumps(
            {"mentions": [{"type": "Vehicle", "name": "Truck", "span": "Truck"}], "facts": []}
        )
        monkeypatch.setattr(jobs, "LLM", lambda **kw: FakeLLM(reply=reply))
        body = ("The Truck fleet of Vehicle units leaves the depot at dawn. " * 6).encode()
        up = f"/api/knowledge/bases/{kb}/documents"
        assert (await c.post(up, files=[("files", ("fleet.txt", body))])).status_code == 202
        await _wait_jobs(kapp)
        root = kapp.state.settings.knowledge_dir / owner / kb
        assert len(list(root.glob("*/fleet.txt"))) == 1  # kept after success
        old_doc = (await c.get(up)).json()[0]["id"]
        sid = await _suggest(kapp, c, "Vehicle")
        r = await c.post(f"{B}/suggestions/{sid}", json={"action": "accept"})
        assert r.status_code == 200, r.text
        assert [q["filename"] for q in r.json()["requeued"]] == ["fleet.txt"]
        await _wait_jobs(kapp)
        async with kapp.state.sessionmaker() as s:
            docs = (await s.scalars(select(Document).order_by(Document.version))).all()
        assert [d.version for d in docs] == [1, 2]
        assert docs[0].id == old_doc and docs[0].superseded_by == docs[1].id
        assert docs[1].status == "indexed"
        assert len(list(root.glob("*/fleet.txt"))) == 1  # the superseded original was pruned
        # Deleting the document removes its original.
        assert (await c.delete(f"/api/knowledge/documents/{docs[1].id}")).status_code == 204
        assert not list(root.glob("*/fleet.txt"))
    finally:
        await c.aclose()
