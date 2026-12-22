import asyncio
import json

import pytest_asyncio
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from zerolag.accounts.models import User
from zerolag.knowledge import jobs
from zerolag.knowledge.models import (
    DocumentSwitch,
    IngestJob,
    KbSetting,
    KnowledgeServiceBase,
    OntologySuggestion,
)
from zerolag.proxy.metering import UsageEvent
from zerolag.proxy.tokens import ModelToken
from zerolag_knowledge.db import create_schema
from zerolag_knowledge.ingest.embed import FakeEmbedder
from zerolag_knowledge.llm import FakeLLM, LLMError
from zerolag_knowledge.models import Document, KnowledgeBase
from zerolag_knowledge.retrieve.rerank import PassThroughReranker

TEXT = "The Alpha plan costs 10 dollars a month and includes email support for every customer. " * 3


@pytest_asyncio.fixture
async def kdb(_engine: AsyncEngine):
    async with _engine.begin() as conn:
        await conn.execute(text("DROP SCHEMA IF EXISTS knowledge CASCADE"))
    await create_schema(_engine)
    async with _engine.begin() as conn:
        await conn.run_sync(KnowledgeServiceBase.metadata.create_all)
    yield async_sessionmaker(_engine, expire_on_commit=False)
    async with _engine.begin() as conn:
        await conn.execute(text("DROP SCHEMA IF EXISTS knowledge CASCADE"))


@pytest_asyncio.fixture
async def kapp(app, kdb, settings, tmp_path):
    app.state.settings = settings.model_copy(update={"knowledge_dir": tmp_path / "k"})
    rt = jobs.runtime(app)
    rt.embedder, rt.reranker = FakeEmbedder(), PassThroughReranker()
    yield app
    await jobs.stop_jobs(app)


async def _kb(app, uid="u1", kb_id="kb1", graph=False):
    async with app.state.sessionmaker() as s:
        if await s.get(User, uid) is None:
            s.add(User(id=uid, email=f"{uid}@x.io", password_hash="x"))
            await s.flush()
        s.add(KnowledgeBase(id=kb_id, account_id=uid, name="K", level="company"))
        if graph:
            s.add(KbSetting(kb_id=kb_id, graph_enabled=True))
        await s.commit()


async def _put(app, tmp_path, name, body, uid="u1", kb_id="kb1"):
    src = tmp_path / f"src-{name}"
    src.write_text(body)
    async with app.state.sessionmaker() as s:
        job = await jobs.enqueue(s, uid, kb_id, src, name, settings=app.state.settings)
    return job.id


async def _wait(app, job_ids, status=("done", "failed")):
    for _ in range(300):
        async with app.state.sessionmaker() as s:
            rows = [await s.get(IngestJob, j) for j in job_ids]
        if all(r.status in status for r in rows) and not jobs.runtime(app).running:
            return rows
        await asyncio.sleep(0.05)
    raise AssertionError([r.status for r in rows])


async def test_enqueue_runs_to_indexed(kapp, tmp_path) -> None:
    await _kb(kapp)
    jid = await _put(kapp, tmp_path, "plans.txt", TEXT)
    async with kapp.state.sessionmaker() as s:
        assert (await s.get(IngestJob, jid)).status == "queued"
    jobs.kick(kapp)
    (job,) = await _wait(kapp, [jid])
    assert job.status == "done" and job.document_id
    async with kapp.state.sessionmaker() as s:
        doc = await s.get(Document, job.document_id)
        assert doc.status == "indexed"
        assert (await s.get(KnowledgeBase, "kb1")).relevance_floor is not None
    # A finished upload is kept as the document's original.
    assert (kapp.state.settings.knowledge_dir / "u1" / "kb1" / jid / "plans.txt").exists()


async def test_unreadable_file_fails_with_sentence(kapp, tmp_path) -> None:
    await _kb(kapp)
    jid = await _put(kapp, tmp_path, "empty.txt", "")
    jobs.kick(kapp)
    (job,) = await _wait(kapp, [jid])
    assert job.status == "failed" and job.error == "This document couldn't be read."
    assert not (kapp.state.settings.knowledge_dir / "u1" / "kb1" / jid).exists()  # failed: removed


async def test_cap_reached_fails_without_model_calls(kapp, tmp_path, monkeypatch) -> None:
    await _kb(kapp, graph=True)
    llm = FakeLLM(reply="{}")
    monkeypatch.setattr(jobs, "LLM", lambda **kw: llm)
    async with kapp.state.sessionmaker() as s:
        user = await s.get(User, "u1")
        user.daily_cap_usd = 1
        tok = ModelToken(owner_id="u1", purpose="knowledge", name="n", token_hash="h", prefix="p")
        s.add(tok)
        await s.flush()
        cols = {c.name for c in UsageEvent.__table__.columns}
        vals = {
            "token_id": tok.id,
            "owner_id": "u1",
            "model_id": "m",
            "cost_usd": 5,
            "input_tokens": 1,
            "output_tokens": 1,
            "status_code": 200,
            "latency_ms": 1,
            "streamed": False,
        }
        s.add(UsageEvent(**{k: v for k, v in vals.items() if k in cols}))
        await s.commit()
    jid = await _put(kapp, tmp_path, "a.txt", TEXT)
    jobs.kick(kapp)
    (job,) = await _wait(kapp, [jid])
    assert job.status == "failed"
    assert job.error.startswith("You've reached your daily spending limit of $1.00.")
    assert llm.calls == []
    async with kapp.state.sessionmaker() as s:
        assert await s.scalar(select(Document.id)) is None


async def test_gateway_down_fails_and_document_not_searchable(kapp, tmp_path, monkeypatch) -> None:
    await _kb(kapp, graph=True)

    class Down:
        async def complete(self, *a, **k):
            raise LLMError("The model gateway could not be reached.")

    async def llm_for(_):
        return Down()

    jobs.runtime(kapp).llm_for = llm_for
    jid = await _put(kapp, tmp_path, "a.txt", TEXT)
    jobs.kick(kapp)
    (job,) = await _wait(kapp, [jid])
    assert job.status == "failed" and job.error == jobs.GATEWAY_DOWN
    async with kapp.state.sessionmaker() as s:
        assert await s.scalar(select(Document.id)) is None


async def test_restart_requeues_and_resets(kapp, tmp_path) -> None:
    await _kb(kapp)
    jid = await _put(kapp, tmp_path, "plans.txt", TEXT)
    async with kapp.state.sessionmaker() as s:
        (await s.get(IngestJob, jid)).status = "running"
        s.add(
            Document(
                id="stuck",
                kb_id="kb1",
                title="t",
                filename="s.txt",
                mime="text/plain",
                sha256="s",
                size=1,
                status="parsing",
            )
        )
        await s.commit()
    await jobs.recover_jobs(kapp)
    (job,) = await _wait(kapp, [jid])
    assert job.status == "done"
    async with kapp.state.sessionmaker() as s:
        assert (await s.get(Document, "stuck")).status == "failed"


async def test_concurrency_limits(kapp, tmp_path, monkeypatch) -> None:
    for uid, kb in (("u1", "kb1"), ("u2", "kb2"), ("u3", "kb3")):
        await _kb(kapp, uid, kb)
    ids = []
    for i in range(5):
        ids.append(await _put(kapp, tmp_path, f"a{i}.txt", TEXT + str(i), "u1", "kb1"))
    for i in range(3):
        ids.append(await _put(kapp, tmp_path, f"b{i}.txt", TEXT + str(i), "u2", "kb2"))
    for i in range(2):
        ids.append(await _put(kapp, tmp_path, f"c{i}.txt", TEXT + str(i), "u3", "kb3"))
    real = jobs.pipeline.ingest
    now, peak, per = 0, 0, {}

    async def slow(session, kb_id, *a, **k):
        nonlocal now, peak
        now += 1
        per[kb_id] = per.get(kb_id, 0) + 1
        peak = max(peak, now)
        assert per[kb_id] <= jobs.PER_ACCOUNT
        await asyncio.sleep(0.2)
        try:
            return await real(session, kb_id, *a, **k)
        finally:
            now -= 1
            per[kb_id] -= 1

    monkeypatch.setattr(jobs.pipeline, "ingest", slow)
    jobs.kick(kapp)
    rows = await _wait(kapp, ids)
    assert all(r.status == "done" for r in rows)
    assert peak == jobs.PER_PROCESS


async def test_switches_carried_on_reupload(kapp, tmp_path) -> None:
    await _kb(kapp)
    j1 = await _put(kapp, tmp_path, "plans.txt", TEXT)
    jobs.kick(kapp)
    (first,) = await _wait(kapp, [j1])
    async with kapp.state.sessionmaker() as s:
        s.add(DocumentSwitch(agent_id="a1", document_id=first.document_id, enabled=False))
        await s.commit()
    j2 = await _put(kapp, tmp_path, "plans.txt", TEXT + " Now it costs 12 dollars.")
    jobs.kick(kapp)
    (second,) = await _wait(kapp, [j2])
    assert second.document_id != first.document_id
    async with kapp.state.sessionmaker() as s:
        sw = await s.get(DocumentSwitch, ("a1", second.document_id))
        assert sw is not None and sw.enabled is False


async def test_suggestions_recorded_and_merged(kapp, tmp_path, monkeypatch) -> None:
    await _kb(kapp, graph=True)
    reply = json.dumps(
        {
            "mentions": [
                {"type": "Vehicle", "name": "Truck One", "span": "Truck One"},
                {"type": "Vehicle", "name": "Truck Two", "span": "Truck Two"},
                {"type": "Person", "name": "Asha", "span": "Asha"},
            ],
            "facts": [],
        }
    )
    llm = FakeLLM(reply=reply)

    monkeypatch.setattr(jobs, "LLM", lambda **kw: llm)
    body = (
        "Truck One and Truck Two were driven by Asha across the northern region yesterday morning. "
        * 2
    )
    j1 = await _put(kapp, tmp_path, "fleet.txt", body)
    jobs.kick(kapp)
    await _wait(kapp, [j1])
    j2 = await _put(
        kapp, tmp_path, "fleet2.txt", body + " More text here about trucks and deliveries."
    )
    jobs.kick(kapp)
    await _wait(kapp, [j2])
    async with kapp.state.sessionmaker() as s:
        rows = (await s.scalars(select(OntologySuggestion))).all()
    assert len(rows) == 1 and rows[0].label == "Vehicle" and rows[0].status == "open"
    assert rows[0].count >= 2 and len(rows[0].examples) <= 3


async def test_deleted_kb_mid_job_fails_cleanly(kapp, tmp_path, monkeypatch) -> None:
    from zerolag.knowledge.scope import delete_kb

    await _kb(kapp)
    jid = await _put(kapp, tmp_path, "plans.txt", TEXT)
    real = jobs.pipeline.ingest

    async def delete_then_ingest(session, kb_id, *a, **k):
        async with kapp.state.sessionmaker() as s2:
            await delete_kb(s2, await s2.get(KnowledgeBase, kb_id))
            await s2.commit()
        return await real(session, kb_id, *a, **k)

    monkeypatch.setattr(jobs.pipeline, "ingest", delete_then_ingest)
    jobs.kick(kapp)
    (job,) = await _wait(kapp, [jid])
    assert job.status == "failed" and job.error
    async with kapp.state.sessionmaker() as s:
        assert await s.scalar(select(Document.id)) is None


class _Down:
    async def complete(self, *a, **k):
        raise LLMError("The model gateway could not be reached.")


async def _tokens(app):
    async with app.state.sessionmaker() as s:
        return (await s.scalars(select(ModelToken).where(ModelToken.purpose == "knowledge"))).all()


async def _indexed(app, kb_id="kb1"):
    async with app.state.sessionmaker() as s:
        return list(
            await s.scalars(
                select(Document).where(
                    Document.kb_id == kb_id,
                    Document.status == "indexed",
                    Document.superseded_by.is_(None),
                )
            )
        )


async def test_failed_reupload_keeps_previous_version(kapp, tmp_path, monkeypatch) -> None:
    await _kb(kapp, graph=True)
    ok = FakeLLM(reply=json.dumps({"mentions": [], "facts": []}))
    monkeypatch.setattr(jobs, "LLM", lambda **kw: ok)
    j1 = await _put(kapp, tmp_path, "plans.txt", TEXT)
    jobs.kick(kapp)
    (first,) = await _wait(kapp, [j1])
    assert first.status == "done"
    monkeypatch.setattr(jobs, "LLM", lambda **kw: _Down())
    j2 = await _put(kapp, tmp_path, "plans.txt", TEXT + " Changed text about plans.")
    jobs.kick(kapp)
    (second,) = await _wait(kapp, [j2])
    assert second.status == "failed" and second.error == jobs.GATEWAY_DOWN
    cur = await _indexed(kapp)
    assert [d.id for d in cur] == [first.document_id]
    async with kapp.state.sessionmaker() as s:
        assert await s.scalar(select(Document.id).where(Document.version == 2)) is None


async def test_cap_hit_mid_ingest_aborts_and_keeps_previous(kapp, tmp_path, monkeypatch) -> None:
    await _kb(kapp, graph=True)
    ok = FakeLLM(reply=json.dumps({"mentions": [], "facts": []}))
    monkeypatch.setattr(jobs, "LLM", lambda **kw: ok)
    j1 = await _put(kapp, tmp_path, "plans.txt", TEXT)
    jobs.kick(kapp)
    (first,) = await _wait(kapp, [j1])

    calls = {"n": 0}

    async def cap(app, account_id):  # clear before extraction, reached after it
        calls["n"] += 1
        return (
            None
            if calls["n"] == 1
            else "You've reached your daily spending limit of $1.00. It renews at 00:00 UTC on 16 Dec (in 3 h 12 m)."
        )

    monkeypatch.setattr(jobs, "_cap_reached", cap)
    monkeypatch.setattr(jobs, "LLM", lambda **kw: _FailsOnce())
    j2 = await _put(kapp, tmp_path, "plans.txt", TEXT + " Changed text about plans.")
    jobs.kick(kapp)
    (second,) = await _wait(kapp, [j2])
    assert second.status == "failed" and "daily spending limit" in second.error
    assert [d.id for d in await _indexed(kapp)] == [first.document_id]


class _FailsOnce:
    async def complete(self, *a, **k):
        raise LLMError("The model gateway refused the request because a usage limit was reached.")


async def test_switch_carried_in_the_same_transaction(kapp, tmp_path, monkeypatch) -> None:
    await _kb(kapp)
    j1 = await _put(kapp, tmp_path, "plans.txt", TEXT)
    jobs.kick(kapp)
    (first,) = await _wait(kapp, [j1])
    async with kapp.state.sessionmaker() as s:
        s.add(DocumentSwitch(agent_id="a1", document_id=first.document_id, enabled=False))
        await s.commit()
    seen = {}
    real = jobs.carry_switches

    async def spy(session, old, new):
        await real(session, old, new)
        # a second connection must not yet see the new version as indexed
        async with kapp.state.sessionmaker() as other:
            seen["visible"] = await other.scalar(
                select(Document.status).where(Document.superseded_by.is_(None), Document.id == new)
            )
        seen["own"] = (await session.get(DocumentSwitch, ("a1", new))).enabled

    monkeypatch.setattr(jobs, "carry_switches", spy)
    j2 = await _put(kapp, tmp_path, "plans.txt", TEXT + " Changed.")
    jobs.kick(kapp)
    (second,) = await _wait(kapp, [j2])
    assert second.status == "done"
    assert seen == {"visible": None, "own": False}


async def test_stop_keeps_upload_and_rerun_succeeds(kapp, tmp_path, monkeypatch) -> None:
    await _kb(kapp)
    jid = await _put(kapp, tmp_path, "plans.txt", TEXT)
    real = jobs.pipeline.ingest
    started = asyncio.Event()

    async def hang(*a, **k):
        started.set()
        await asyncio.sleep(60)

    monkeypatch.setattr(jobs.pipeline, "ingest", hang)
    jobs.kick(kapp)
    await asyncio.wait_for(started.wait(), 5)
    await jobs.stop_jobs(kapp)
    d = kapp.state.settings.knowledge_dir / "u1" / "kb1" / jid
    assert d.exists()
    async with kapp.state.sessionmaker() as s:
        assert (await s.get(IngestJob, jid)).status == "running"
    monkeypatch.setattr(jobs.pipeline, "ingest", real)
    await jobs.recover_jobs(kapp)
    (job,) = await _wait(kapp, [jid])
    assert job.status == "done" and d.exists()


async def test_job_token_revoked_after_success_and_failure(kapp, tmp_path, monkeypatch) -> None:
    await _kb(kapp, graph=True)
    tokens = []
    ok = FakeLLM(reply=json.dumps({"mentions": [], "facts": []}))

    def make(**kw):
        tokens.append(kw["token"])
        return ok

    monkeypatch.setattr(jobs, "LLM", make)
    j1 = await _put(kapp, tmp_path, "a.txt", TEXT)
    jobs.kick(kapp)
    await _wait(kapp, [j1])
    monkeypatch.setattr(jobs, "LLM", lambda **kw: _Down())
    j2 = await _put(kapp, tmp_path, "b.txt", TEXT + " other")
    jobs.kick(kapp)
    await _wait(kapp, [j2])
    rows = await _tokens(kapp)
    assert len(rows) == 2 and all(r.revoked_at is not None for r in rows)
    async with kapp.state.sessionmaker() as s:
        assert (await s.get(IngestJob, j1)).claimed_by


def _failed_doc(doc_id: str, filename: str = "plans.txt") -> Document:
    return Document(
        id=doc_id, kb_id="kb1", title="Plans", filename=filename, mime="text/plain",
        sha256=f"sha-{doc_id}", size=1, status="failed", error="x",
    )  # fmt: skip


async def test_success_removes_earlier_failed_rows_of_the_file(kapp, tmp_path) -> None:
    await _kb(kapp)
    async with kapp.state.sessionmaker() as s:
        s.add(_failed_doc("dfail1"))
        s.add(_failed_doc("dother", "other.txt"))
        await s.commit()
    jid = await _put(kapp, tmp_path, "plans.txt", TEXT)
    jobs.kick(kapp)
    (job,) = await _wait(kapp, [jid])
    assert job.status == "done"
    async with kapp.state.sessionmaker() as s:
        ids = set(await s.scalars(select(Document.id)))
    assert ids == {job.document_id, "dother"}


async def test_failed_reextraction_gives_the_document_its_hash_back(kapp, tmp_path) -> None:
    await _kb(kapp)
    j1 = await _put(kapp, tmp_path, "plans.txt", TEXT)
    jobs.kick(kapp)
    (first,) = await _wait(kapp, [j1])
    async with kapp.state.sessionmaker() as s:
        doc = await s.get(Document, first.document_id)
        real = doc.sha256
        doc.sha256 = "reextract-rx1"
        await s.commit()
    j2 = await _put(kapp, tmp_path, "plans.txt", "")  # unreadable: the job fails
    async with kapp.state.sessionmaker() as s:
        job = await s.get(IngestJob, j2)
        job.reextract_of, job.prior_sha256 = first.document_id, real
        await s.commit()
    jobs.kick(kapp)
    (second,) = await _wait(kapp, [j2])
    assert second.status == "failed"
    async with kapp.state.sessionmaker() as s:
        assert (await s.get(Document, first.document_id)).sha256 == real


def test_long_filenames_keep_their_extension() -> None:
    name = "a" * 300 + ".pdf"
    out = jobs.clean_filename(name)
    assert len(out) == 200 and out.endswith("a.pdf") and out.count(".") == 1
    assert jobs.clean_filename("../x/.hidden.txt") == "hidden.txt"
