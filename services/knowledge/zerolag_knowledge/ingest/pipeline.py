import asyncio
import hashlib
import mimetypes
import uuid
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag_knowledge.ingest.chunk import chunk
from zerolag_knowledge.ingest.embed import Embedder
from zerolag_knowledge.ingest.parse import ParseError, parse
from zerolag_knowledge.models import Chunk, Document, KnowledgeBase

GRAPH_CONCURRENCY = 4

MAX_BYTES = 50 * 1024 * 1024
TOO_LARGE = "This file is larger than 50 MB."
COULD_NOT_READ = "This document couldn't be read."
LOW_QUALITY_MESSAGE = "Some pages of this document had little readable text."

_MIMES = {
    ".md": "text/markdown",
    ".csv": "text/csv",
    ".txt": "text/plain",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}


class FileTooLargeError(Exception):
    """Raised with the sentence to show the person."""

    def __init__(self) -> None:
        super().__init__(TOO_LARGE)


def _title_from(filename: str) -> str:
    stem = Path(filename).stem.replace("_", " ").replace("-", " ").strip()
    return stem[:1].upper() + stem[1:] if stem else filename


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _process(path: Path, title: str, embedder: Embedder):
    parsed = parse(path)
    drafts = chunk(parsed, title)
    if not drafts:
        raise ParseError("no text")
    vectors = embedder.embed_docs([f"{d.header}\n{d.text}" for d in drafts])
    return parsed, drafts, vectors


async def ingest(
    session: AsyncSession,
    kb_id: str,
    path: str | Path,
    *,
    embedder: Embedder,
    title: str | None = None,
    graph: bool = False,
    ontology=None,
    llm=None,
    extract_model: str | None = None,
    escalate_model: str | None = None,
) -> Document:
    """Parse, chunk, embed and store one file. Commits.

    Same sha256 in the kb: the existing document comes back untouched (unless it had failed,
    in which case it is processed again in place). Same filename with new content: a new
    version; the old version's chunks are deleted and it is marked superseded, in the same
    transaction that stores the new chunks.

    Replacing a version first removes everything the old version put in the account graph
    (`delete_document`), so a changed document leaves no stale facts. With `graph=True` and an
    ontology and llm, each chunk worth it is extracted and stored in the account graph; failed
    extractions are counted on the document (`graph_failed_chunks`), never raised.
    """
    path = Path(path)
    size = path.stat().st_size
    if size > MAX_BYTES:
        raise FileTooLargeError
    sha = await asyncio.to_thread(_sha256, path)
    filename = path.name

    same = await session.scalar(
        select(Document).where(
            Document.kb_id == kb_id,
            Document.sha256 == sha,
            Document.superseded_by.is_(None),
        )
    )
    if same is not None and same.status != "failed":
        return same
    previous = await session.scalar(
        select(Document)
        .where(
            Document.kb_id == kb_id,
            Document.filename == filename,
            Document.superseded_by.is_(None),
            Document.status == "indexed",
            Document.sha256 != sha,
        )
        .order_by(Document.version.desc())
    )

    doc_title = title or _title_from(filename)
    mime = mimetypes.guess_type(filename)[0] or _MIMES.get(path.suffix.lower(), "")
    mime = _MIMES.get(path.suffix.lower(), mime) or "application/octet-stream"

    if same is not None:
        doc = same
        doc.status, doc.error = "parsing", None
    else:
        doc = Document(
            id=uuid.uuid4().hex,
            kb_id=kb_id,
            title=doc_title,
            filename=filename,
            mime=mime,
            sha256=sha,
            size=size,
            status="parsing",
            version=(previous.version + 1) if previous else 1,
        )
        session.add(doc)

    try:
        parsed, drafts, vectors = await asyncio.to_thread(_process, path, doc.title, embedder)
    except Exception:  # noqa: BLE001 - any failure to read is shown as one plain sentence
        # The old version (if any) stays searchable: a failed upload replaces nothing.
        doc.status, doc.error = "failed", COULD_NOT_READ
        await session.commit()
        return doc

    from zerolag_knowledge.graph.store import delete_document

    if previous is not None:
        await delete_document(session, previous.id, keep_row=True, commit=False)
        previous.superseded_by = doc.id
    if same is not None:  # a failed document processed again: drop anything it left behind
        await delete_document(session, same.id, keep_row=True, commit=False)
    await session.flush()  # the document row must exist before its chunks
    rows = [
        Chunk(
            id=uuid.uuid4().hex,
            document_id=doc.id,
            kb_id=kb_id,
            ordinal=d.ordinal,
            text=d.text,
            header=d.header,
            unit_kind=d.unit_kind,
            unit_label=d.unit_label,
            page=d.page,
            tokens=d.tokens,
            embedding=v,
        )
        for d, v in zip(drafts, vectors, strict=True)
    ]
    session.add_all(rows)
    await session.flush()
    account_id = await session.scalar(
        select(KnowledgeBase.account_id).where(KnowledgeBase.id == kb_id)
    )
    doc.graph_failed_chunks, doc.graph_cost_usd = 0, 0.0
    if graph and ontology is not None and llm is not None:
        await _build_graph(
            session,
            account_id,
            doc,
            rows,
            ontology=ontology,
            llm=llm,
            embedder=embedder,
            extract_model=extract_model,
            escalate_model=escalate_model,
        )
    doc.status, doc.quality, doc.error = "indexed", parsed.quality, None
    await session.commit()
    from zerolag_knowledge.graph.view import invalidate

    invalidate(account_id)
    return doc


async def _build_graph(
    session: AsyncSession,
    account_id: str,
    doc: Document,
    rows: list[Chunk],
    *,
    ontology,
    llm,
    embedder: Embedder,
    extract_model: str | None,
    escalate_model: str | None,
) -> None:
    """Extract every chunk worth it (at most GRAPH_CONCURRENCY calls at once), then store the
    results in chunk order. A chunk that fails to extract or store is counted, not raised."""
    from zerolag_knowledge.graph.extract import Extraction, extract
    from zerolag_knowledge.graph.skip import doc_repeats, should_skip
    from zerolag_knowledge.graph.store import store_extraction

    repeats = doc_repeats(rows)
    seen: set[str] = set()
    todo = [c for c in rows if not should_skip(c, doc_repeats=repeats, seen=seen)]
    gate = asyncio.Semaphore(GRAPH_CONCURRENCY)
    kwargs = {"llm": llm, "doc_title": doc.title}
    if extract_model:
        kwargs["model"] = extract_model
    if escalate_model:
        kwargs["escalate_model"] = escalate_model

    async def one(c: Chunk) -> Extraction:
        async with gate:
            try:
                return await extract(c, ontology, **kwargs)
            except Exception:  # noqa: BLE001 extract never raises; this is a last guard
                return Extraction(failed=True)

    results = await asyncio.gather(*(one(c) for c in todo))
    failed, cost = 0, 0.0
    for c, ex in zip(todo, results, strict=True):
        cost += ex.cost_usd
        if ex.failed:
            failed += 1
            continue
        try:
            async with session.begin_nested():
                await store_extraction(
                    session, account_id, c, ex, ontology=ontology, embedder=embedder
                )
        except Exception:  # noqa: BLE001 one bad chunk must not lose the whole document
            failed += 1
    doc.graph_failed_chunks, doc.graph_cost_usd = failed, round(cost, 6)
