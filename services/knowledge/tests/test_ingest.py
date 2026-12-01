import shutil
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from zerolag_knowledge.ingest import (
    COULD_NOT_READ,
    LOW_QUALITY_MESSAGE,
    TOO_LARGE,
    FakeEmbedder,
    FastEmbedder,
    FileTooLargeError,
    ingest,
)
from zerolag_knowledge.models import Chunk, Document, KnowledgeBase

DOCS = Path(__file__).resolve().parent.parent / "evals" / "corpus1" / "documents"


@pytest.fixture
async def session(kdb):
    maker = async_sessionmaker(kdb, expire_on_commit=False)
    async with maker() as s:
        s.add(KnowledgeBase(id="kb1", account_id="a1", name="KB", level="company"))
        s.add(KnowledgeBase(id="kb2", account_id="a1", name="KB2", level="company"))
        await s.commit()
        yield s


async def chunks_of(session: AsyncSession, doc_id: str) -> list[Chunk]:
    rows = await session.scalars(
        select(Chunk).where(Chunk.document_id == doc_id).order_by(Chunk.ordinal)
    )
    return list(rows)


async def test_ingest_stores_chunks_with_units_and_embeddings(session):
    doc = await ingest(session, "kb1", DOCS / "price_list_2026.xlsx", embedder=FakeEmbedder())
    assert (doc.status, doc.quality, doc.version, doc.error) == ("indexed", "ok", 1, None)
    assert doc.title == "Price list 2026" and doc.filename == "price_list_2026.xlsx"
    assert doc.mime.endswith("spreadsheetml.sheet") and len(doc.sha256) == 64
    chunks = await chunks_of(session, doc.id)
    assert chunks and all(c.unit_kind == "sheet_row" and c.embedding is not None for c in chunks)
    assert len(chunks[0].embedding) == 768
    assert "Skyline Heights Pune!r2" in {c.unit_label for c in chunks}
    assert chunks[0].header.startswith("[Price list 2026 ›")
    assert [c.ordinal for c in chunks] == list(range(len(chunks)))


async def test_same_file_again_is_a_no_op(session):
    emb = FakeEmbedder()
    first = await ingest(session, "kb1", DOCS / "price_list_2026.xlsx", embedder=emb)
    n = await session.scalar(select(func.count()).select_from(Chunk))
    again = await ingest(session, "kb1", DOCS / "price_list_2026.xlsx", embedder=emb)
    assert again.id == first.id
    assert await session.scalar(select(func.count()).select_from(Chunk)) == n
    assert await session.scalar(select(func.count()).select_from(Document)) == 1
    # the same bytes in another kb are a separate document
    other = await ingest(session, "kb2", DOCS / "price_list_2026.xlsx", embedder=emb)
    assert other.id != first.id


async def test_changed_file_replaces_old_chunks(session, tmp_path):
    f = tmp_path / "stock.csv"
    f.write_text("Item,Qty\nbolt,3\nnut,5\n")
    emb = FakeEmbedder()
    v1 = await ingest(session, "kb1", f, embedder=emb)
    old_ids = {c.id for c in await chunks_of(session, v1.id)}
    assert old_ids

    f.write_text("Item,Qty\nbolt,4\nwasher,9\n")
    v2 = await ingest(session, "kb1", f, embedder=emb)
    assert v2.id != v1.id and v2.version == 2
    await session.refresh(v1)
    assert v1.superseded_by == v2.id and v2.superseded_by is None
    assert await chunks_of(session, v1.id) == []
    new = await chunks_of(session, v2.id)
    joined = " ".join(c.text for c in new)
    assert "washer" in joined and "nut" not in joined
    remaining = {c.id for c in (await session.scalars(select(Chunk))).all()}
    assert not (remaining & old_ids)

    f.write_text("Item,Qty\nbolt,5\n")
    v3 = await ingest(session, "kb1", f, embedder=emb)
    assert v3.version == 3
    await session.refresh(v2)
    assert v2.superseded_by == v3.id


async def test_failed_new_version_keeps_the_old_one(session, tmp_path):
    f = tmp_path / "data.xlsx"
    shutil.copy(DOCS / "price_list_2026.xlsx", f)
    emb = FakeEmbedder()
    v1 = await ingest(session, "kb1", f, embedder=emb)
    f.write_bytes(b"corrupt now")
    v2 = await ingest(session, "kb1", f, embedder=emb)
    assert v2.status == "failed"
    await session.refresh(v1)
    assert v1.superseded_by is None and await chunks_of(session, v1.id)


async def test_file_over_50_mb_is_refused_with_a_sentence(session, tmp_path):
    big = tmp_path / "big.csv"
    with big.open("wb") as fh:
        fh.truncate(50 * 1024 * 1024 + 1)
    with pytest.raises(FileTooLargeError) as e:
        await ingest(session, "kb1", big, embedder=FakeEmbedder())
    assert str(e.value) == "This file is larger than 50 MB." == TOO_LARGE
    assert await session.scalar(select(func.count()).select_from(Document)) == 0


async def test_unreadable_file_is_marked_failed(session, tmp_path):
    f = tmp_path / "broken.xlsx"
    f.write_bytes(b"this is not a spreadsheet")
    doc = await ingest(session, "kb1", f, embedder=FakeEmbedder())
    assert doc.status == "failed"
    assert doc.error == "This document couldn't be read." == COULD_NOT_READ
    assert await chunks_of(session, doc.id) == []
    # a failed file can be uploaded again after it is fixed
    shutil.copy(DOCS / "price_list_2026.xlsx", f)
    fixed = await ingest(session, "kb1", f, embedder=FakeEmbedder())
    assert fixed.status == "indexed" and fixed.version == 1


async def test_unsupported_type_is_marked_failed(session, tmp_path):
    f = tmp_path / "setup.exe"
    f.write_bytes(b"MZ")
    doc = await ingest(session, "kb1", f, embedder=FakeEmbedder())
    assert (doc.status, doc.error) == ("failed", COULD_NOT_READ)


@pytest.mark.slow
async def test_pdf_and_scanned_image_end_to_end(session):
    emb = FakeEmbedder()
    pdf = await ingest(session, "kb1", DOCS / "brochure_skyline_heights_pune.pdf", embedder=emb)
    png = await ingest(session, "kb1", DOCS / "scanned_handover_circular.png", embedder=emb)
    assert pdf.status == png.status == "indexed"
    assert pdf.quality == png.quality == "ok"
    pages = {c.unit_label for c in await chunks_of(session, pdf.id)}
    assert pages == {"1", "2", "3"}
    scan = await chunks_of(session, png.id)
    assert any("15 January 2027" in c.text and c.unit_label == "1" for c in scan)
    assert LOW_QUALITY_MESSAGE == "Some pages of this document had little readable text."


@pytest.mark.slow
async def test_blank_page_flags_low_quality(session, tmp_path):
    from reportlab.pdfgen import canvas

    f = tmp_path / "mixed.pdf"
    c = canvas.Canvas(str(f))
    c.drawString(72, 700, "Quarterly summary: revenue grew by twelve percent over last year.")
    c.showPage()
    c.showPage()  # blank page
    c.save()
    doc = await ingest(session, "kb1", f, embedder=FakeEmbedder())
    assert doc.status == "indexed" and doc.quality == "low"


@pytest.mark.slow
def test_fast_embedder_is_nomic_768():
    emb = FastEmbedder()
    [d] = emb.embed_docs(["Possession of Skyline Heights is due in March 2028."])
    q = emb.embed_query("When is possession due?")
    assert len(d) == len(q) == 768
    unrelated = emb.embed_docs(["Annual leave carries forward up to twelve days."])[0]

    def dot(a, b):
        return sum(x * y for x, y in zip(a, b, strict=True))

    assert dot(q, d) > dot(q, unrelated)


async def test_old_content_again_becomes_the_current_version(session, tmp_path):
    f = tmp_path / "stock.csv"
    emb = FakeEmbedder()
    f.write_text("Item,Qty\nbolt,3\n")
    v1 = await ingest(session, "kb1", f, embedder=emb)
    f.write_text("Item,Qty\nbolt,4\n")
    v2 = await ingest(session, "kb1", f, embedder=emb)
    f.write_text("Item,Qty\nbolt,3\n")  # back to the first content
    v3 = await ingest(session, "kb1", f, embedder=emb)
    assert v3.id not in (v1.id, v2.id) and v3.version == 3
    await session.refresh(v2)
    assert v2.superseded_by == v3.id and v3.superseded_by is None
    assert await chunks_of(session, v2.id) == [] and await chunks_of(session, v3.id)
