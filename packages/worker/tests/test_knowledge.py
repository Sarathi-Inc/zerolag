"""Knowledge ingestion (#78): parsing, chunking, scanning and the durable pipeline.

The pipeline tests need PostgreSQL (AGENT_BUILDER_DATABASE_URL). Real Tika and
ClamAV are used when AGENT_BUILDER_TIKA_URL and AGENT_BUILDER_CLAMAV_ADDR are set.
"""

import asyncio
import itertools
import os
import struct
import uuid
from contextlib import asynccontextmanager

import pytest

from agent_worker.knowledge.activities import (
    DocumentTooLarge,
    Ingestion,
    KnowledgeActivities,
    build_knowledge_worker,
)
from agent_worker.knowledge.chunker import chunk, count_tokens
from agent_worker.knowledge.parser import (
    Block,
    DocumentNotParseable,
    FakeParser,
    TikaParser,
    blocks_from_xhtml,
)
from agent_worker.knowledge.scanner import (
    ClamdScanner,
    FakeScanner,
    ScannerUnavailable,
    parse_reply,
)
from agent_worker.payloads import InMemoryObjectStore

DATABASE_URL = os.environ.get("AGENT_BUILDER_DATABASE_URL")
TIKA_URL = os.environ.get("AGENT_BUILDER_TIKA_URL")
CLAMAV_ADDR = os.environ.get("AGENT_BUILDER_CLAMAV_ADDR")
# The standard antivirus test file: harmless, and detected by every scanner.
EICAR = rb"X5O!P%@AP[4\PZX54(P^)7CC)7}$EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*"
HANDBOOK = b"# Refunds\nRefunds within 30 days.\n## Exceptions\nGift cards are final.\n"


# --- parsing ---------------------------------------------------------------------------


def test_xhtml_becomes_headings_paragraphs_and_pages():
    xhtml = """<html><head><title>T</title><script>x()</script></head><body>
      <div class="page"><h1>Refunds</h1><p>Within <b>30</b> days.</p></div>
      <div class="page"><h2>Exceptions</h2><ul><li>Gift cards</li><li>Sale items</li></ul>
      <table><tr><td>Cell</td></tr></table></div></body></html>"""
    assert blocks_from_xhtml(xhtml) == [
        Block("Refunds", 1, 1),
        Block("Within 30 days.", None, 1),
        Block("Exceptions", 2, 2),
        Block("Gift cards", None, 2),
        Block("Sale items", None, 2),
        Block("Cell", None, 2),
    ]


@pytest.mark.skipif(not TIKA_URL, reason="set AGENT_BUILDER_TIKA_URL to test Apache Tika")
async def test_tika_parses_a_document():
    html = b"<html><body><h1>Refunds</h1><p>Within 30 days.</p></body></html>"
    doc = await TikaParser(TIKA_URL).parse(html, media_type="text/html")
    assert Block("Refunds", 1) in doc.blocks
    assert Block("Within 30 days.") in doc.blocks


@pytest.mark.skipif(not TIKA_URL, reason="set AGENT_BUILDER_TIKA_URL to test Apache Tika")
async def test_tika_refuses_a_corrupt_document():
    with pytest.raises(DocumentNotParseable):
        await TikaParser(TIKA_URL).parse(b"%PDF-1.7 broken", media_type="application/pdf")


# --- chunking ----------------------------------------------------------------------------


def test_chunks_follow_headings():
    blocks = [
        Block("Policies", 1),
        Block("Refunds", 2),
        Block("Within 30 days.", page=1),
        Block("Exceptions", 2),
        Block("Gift cards are final.", page=2),
    ]
    chunks = chunk(blocks)
    assert [(c.text, c.heading_path, c.page) for c in chunks] == [
        ("Within 30 days.", ("Policies", "Refunds"), 1),
        ("Gift cards are final.", ("Policies", "Exceptions"), 2),
    ]
    assert [c.index for c in chunks] == [0, 1]


def test_long_sections_are_split_near_the_target_with_overlap():
    paragraphs = [Block(" ".join(f"w{p}_{i}" for i in range(40)) + ".") for p in range(30)]
    chunks = chunk([Block("Long", 1), *paragraphs], target=100, overlap=10)
    assert len(chunks) > 5
    assert all(c.token_count <= 100 for c in chunks)
    for before, after in itertools.pairwise(chunks):
        assert before.text.split()[-1] in after.text  # the overlap carries over


def test_a_huge_paragraph_is_split_on_sentences_then_words():
    text = "One two three. " * 200 + " ".join(["word"] * 400)
    chunks = chunk([Block(text)], target=50, overlap=5)
    assert all(c.token_count <= 50 for c in chunks)
    assert "".join(c.text for c in chunks).count("word") >= 400


def test_chunking_is_deterministic_and_skips_empty_documents():
    blocks = [Block("H", 1), *(Block(f"Sentence {i}.") for i in range(100))]
    assert chunk(blocks, target=40, overlap=4) == chunk(blocks, target=40, overlap=4)
    assert chunk([Block("Only a heading", 1)]) == []
    assert count_tokens("Hello, world!") == 4


# --- scanning ------------------------------------------------------------------------------


def test_clamd_replies_are_read():
    assert parse_reply("stream: OK").clean
    found = parse_reply("stream: Eicar-Test-Signature FOUND")
    assert not found.clean and found.signature == "Eicar-Test-Signature"
    with pytest.raises(ScannerUnavailable):
        parse_reply("INSTREAM size limit exceeded. ERROR")


@asynccontextmanager
async def fake_clamd():
    """A tiny clamd that speaks INSTREAM, to check our framing."""
    received = bytearray()

    async def handle(reader, writer):
        assert await reader.readexactly(10) == b"zINSTREAM\0"
        while True:
            (size,) = struct.unpack("!I", await reader.readexactly(4))
            if size == 0:
                break
            received.extend(await reader.readexactly(size))
        verdict = (
            b"stream: Eicar-Test-Signature FOUND\0" if b"EICAR" in received else b"stream: OK\0"
        )
        writer.write(verdict)
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    try:
        yield server.sockets[0].getsockname()[1], received
    finally:
        server.close()


async def test_files_are_streamed_to_clamd_in_frames():
    async with fake_clamd() as (port, received):
        scanner = ClamdScanner("127.0.0.1", port)
        scanner.chunk_size = 7  # many frames
        data = b"a fairly ordinary document " * 10
        assert (await scanner.scan(data)).clean
        assert bytes(received) == data


async def test_an_unreachable_scanner_is_an_outage_not_a_verdict():
    with pytest.raises(ScannerUnavailable):
        await ClamdScanner("127.0.0.1", 1, timeout=2).scan(b"x")


@pytest.mark.skipif(not CLAMAV_ADDR, reason="set AGENT_BUILDER_CLAMAV_ADDR to test ClamAV")
async def test_clamav_finds_the_test_virus():
    host, port = CLAMAV_ADDR.rsplit(":", 1)
    scanner = ClamdScanner(host, int(port))
    assert (await scanner.scan(b"hello")).clean
    result = await scanner.scan(EICAR)
    assert not result.clean and "Eicar" in result.signature


# --- the pipeline, end to end ----------------------------------------------------------------

needs_db = pytest.mark.skipif(not DATABASE_URL, reason="set AGENT_BUILDER_DATABASE_URL")


@asynccontextmanager
async def pipeline(env, *, scanner=None, parser=None):
    from platform_db import Database, connect, migrate
    from platform_db.knowledge import KnowledgeStore

    schema = f"test_{uuid.uuid4().hex[:12]}"
    await migrate(DATABASE_URL, schema=schema)
    db = await Database.connect(DATABASE_URL, schema=schema, role="agent_builder_app")
    store, objects = KnowledgeStore(db), InMemoryObjectStore()
    acts = KnowledgeActivities(
        store=store,
        objects=objects,
        scanner=scanner or FakeScanner(),
        parser=parser or FakeParser(),
    )
    queue = f"kq-{uuid.uuid4().hex[:8]}"
    tenant = await db.create_tenant("Acme")
    src = await store.create_source(
        tenant, name="Handbook", created_by="alice", allowed_principals=["*"]
    )
    try:
        async with build_knowledge_worker(
            env.client, acts, task_queue=queue, max_cached_workflows=0
        ):
            ingestion = Ingestion(env.client, store, objects, task_queue=queue)
            yield ingestion, store, src, acts
    finally:
        await db.close()
        conn = await connect(DATABASE_URL)
        try:
            await conn.execute(f'DROP SCHEMA "{schema}" CASCADE')
        finally:
            await conn.close()


async def ingest(env, ingestion, src, data, **kw):
    v = await ingestion.upload(src.tenant_id, src.id, data, **kw)
    result = await env.client.get_workflow_handle(ingestion.workflow_id(v)).result()
    return v, result


@needs_db
async def test_an_upload_is_ingested_and_becomes_active(env):
    async with pipeline(env) as (ingestion, store, src, _acts):
        v, result = await ingest(env, ingestion, src, HANDBOOK, filename="handbook.md")
        assert result == "ready"
        # Stored sealed: marked plain here (no key service), encrypted where there is one.
        assert ingestion.objects.get(v.object_key) == b"ABF0" + HANDBOOK
        done = await store.get_version(src.tenant_id, src.id, v.version)
        assert (done.status, done.chunk_count) == ("ready", 2)
        assert (await store.get_source(src.tenant_id, src.id)).active_version == 1
        chunks = await store.chunks(src.tenant_id, src.id, 1)
        assert [c.heading_path for c in chunks] == [("Refunds",), ("Refunds", "Exceptions")]


@needs_db
async def test_the_same_upload_twice_is_ingested_once(env):
    async with pipeline(env) as (ingestion, _store, src, acts):
        first, _ = await ingest(env, ingestion, src, HANDBOOK)
        again, result = await ingest(env, ingestion, src, HANDBOOK)
        assert (again.version, result) == (first.version, "ready")
        assert acts.scanner.scanned == 1 and acts.parser.parsed == 1


@needs_db
async def test_malware_is_quarantined_and_never_parsed(env):
    async with pipeline(env) as (ingestion, store, src, acts):
        v, result = await ingest(env, ingestion, src, b"hello EICAR world")
        assert result == "failed"
        failed = await store.get_version(src.tenant_id, src.id, v.version)
        assert (failed.status, failed.quarantined) == ("failed", True)
        assert failed.error == {"reason": "malware", "detail": "Fake-Test-Signature"}
        assert acts.parser.parsed == 0
        assert await store.chunks(src.tenant_id, src.id, v.version) == []
        assert (await store.get_source(src.tenant_id, src.id)).active_version is None


@needs_db
async def test_a_failed_new_version_leaves_the_last_ready_one_active(env):
    async with pipeline(env) as (ingestion, store, src, acts):
        await ingest(env, ingestion, src, HANDBOOK)
        acts.parser.fail = DocumentNotParseable("corrupt")
        v2, result = await ingest(env, ingestion, src, b"# New\nbroken")
        assert result == "failed"
        failed = await store.get_version(src.tenant_id, src.id, v2.version)
        assert failed.error["reason"] == "unparseable"
        assert (await store.get_source(src.tenant_id, src.id)).active_version == 1


@needs_db
async def test_a_document_with_no_text_fails(env):
    async with pipeline(env) as (ingestion, store, src, _acts):
        v, result = await ingest(env, ingestion, src, b"# Only a heading\n")
        assert result == "failed"
        assert (await store.get_version(src.tenant_id, src.id, v.version)).error[
            "reason"
        ] == "empty"


@needs_db
async def test_a_scanner_outage_waits_and_then_continues(env):
    async with pipeline(env, scanner=FakeScanner(unavailable=2)) as (ingestion, _store, src, acts):
        _v, result = await ingest(env, ingestion, src, HANDBOOK)
        assert result == "ready" and acts.scanner.scanned == 1


@needs_db
async def test_a_tampered_original_is_refused(env):
    async with pipeline(env) as (ingestion, store, src, _acts):
        original_put = ingestion.objects.put
        ingestion.objects.put = lambda key, data: original_put(key, data + b"tampered")
        v, result = await ingest(env, ingestion, src, HANDBOOK)
        assert result == "failed"
        assert (await store.get_version(src.tenant_id, src.id, v.version)).error[
            "reason"
        ] == "integrity"


@needs_db
async def test_oversized_uploads_are_refused_before_storage(env):
    async with pipeline(env) as (ingestion, _store, src, _acts):
        ingestion.max_bytes = 10
        with pytest.raises(DocumentTooLarge):
            await ingestion.upload(src.tenant_id, src.id, HANDBOOK)
