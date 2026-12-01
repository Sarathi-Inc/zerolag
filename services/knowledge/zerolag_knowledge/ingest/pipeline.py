import asyncio
import hashlib
import inspect
import mimetypes
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag_knowledge.ingest.chunk import chunk
from zerolag_knowledge.ingest.dates import document_date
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


class KnowledgeError(Exception):
    """Raised with a plain sentence to show the person."""


KB_GONE = "This knowledge base no longer exists."


@dataclass(frozen=True)
class ExtractionStats:
    """What graph extraction did before anything is stored."""

    extracted: int  # chunks whose extraction worked
    failed: int  # chunks whose extraction failed
    cost_usd: float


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
    abort_if: Callable[[ExtractionStats], "str | None"] | None = None,
    on_supersede: Callable[[AsyncSession, str, str], object] | None = None,
    before_commit: Callable[[AsyncSession, Document], object] | None = None,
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

    `abort_if(stats)` (sync or async) runs under the account lock, before anything is replaced
    or stored; a returned sentence raises KnowledgeError and commits nothing, so the previous
    version stays current. `on_supersede(session, old_id, new_id)` (sync or async) runs in the
    final transaction, just before the commit, when this version replaces an older one.
    `before_commit(session, doc)` (sync or async) runs there too, whenever a new version is stored.
    """
    path = Path(path)
    size = path.stat().st_size
    if size > MAX_BYTES:
        raise FileTooLargeError
    sha = await asyncio.to_thread(_sha256, path)
    filename = path.name

    same = await _current_same(session, kb_id, sha)
    if same is not None and same.status != "failed":
        return same
    previous = await _current_previous(session, kb_id, filename, sha)

    doc_title = title or _title_from(filename)
    mime = mimetypes.guess_type(filename)[0] or _MIMES.get(path.suffix.lower(), "")
    mime = _MIMES.get(path.suffix.lower(), mime) or "application/octet-stream"
    account_id = await session.scalar(
        select(KnowledgeBase.account_id).where(KnowledgeBase.id == kb_id)
    )
    if account_id is None:
        await session.rollback()
        raise KnowledgeError(KB_GONE)
    same_id = same.id if same is not None else None
    version = (previous.version + 1) if previous is not None else 1
    doc_id = same_id or uuid.uuid4().hex
    if same is not None:
        doc_title = same.title
    # Nothing is written yet: end the read transaction so no lock is held while parsing, embedding
    # and extracting (the model calls can take minutes).
    await session.commit()

    async def document_row(reuse_id: str | None, version: int) -> Document:
        """The failed document processed again in place, or a new row (also when the failed one
        was deleted meanwhile)."""
        if reuse_id is not None:
            doc = await session.get(Document, reuse_id, populate_existing=True)
            if doc is not None:
                doc.status, doc.error = "parsing", None
                return doc
        doc = Document(
            id=doc_id,
            kb_id=kb_id,
            title=doc_title,
            filename=filename,
            mime=mime,
            sha256=sha,
            size=size,
            status="parsing",
            version=version,
        )
        session.add(doc)
        return doc

    try:
        parsed, drafts, vectors = await asyncio.to_thread(_process, path, doc_title, embedder)
    except Exception:  # noqa: BLE001 - any failure to read is shown as one plain sentence
        # The old version (if any) stays searchable: a failed upload replaces nothing.
        if await _kb_account(session, kb_id) is None:
            await session.rollback()
            raise KnowledgeError(KB_GONE) from None
        doc = await document_row(same_id, version)
        doc.status, doc.error = "failed", COULD_NOT_READ
        await session.commit()
        return doc

    rows = [
        Chunk(
            id=uuid.uuid4().hex,
            document_id=doc_id,
            kb_id=kb_id,
            ordinal=d.ordinal,
            text=d.text,
            header=d.header,
            unit_kind=d.unit_kind,
            unit_label=d.unit_label,
            page=d.page,
            tokens=d.tokens,
            effective_date=d.effective_date,
            row_units=d.row_units,
            embedding=v,
        )
        for d, v in zip(drafts, vectors, strict=True)
    ]
    extracted: list = []
    failed, cost = 0, 0.0
    if graph and ontology is not None and llm is not None:
        extracted, failed, cost = await _extract_all(
            rows,
            doc_title,
            ontology=ontology,
            llm=llm,
            extract_model=extract_model,
            escalate_model=escalate_model,
        )

    # One short transaction, under the account lock: replace the old version, store chunks and
    # graph. No model call happens from here on.
    from zerolag_knowledge.graph.store import delete_document, lock_account, store_extraction

    await lock_account(session, account_id)
    # Another upload may have finished while we were extracting: decide again from what is
    # current now, under the lock.
    if await _kb_account(session, kb_id) is None:
        await session.rollback()
        raise KnowledgeError(KB_GONE)
    same = await _current_same(session, kb_id, sha)
    if same is not None and same.status != "failed":
        await session.rollback()  # the same bytes are already in: this run's work is dropped
        await session.refresh(same)
        return same
    if abort_if is not None:
        verdict = abort_if(ExtractionStats(len(extracted), failed, cost))
        if inspect.isawaitable(verdict):
            verdict = await verdict
        if verdict:
            await session.rollback()
            raise KnowledgeError(verdict)
    reuse_id = same.id if same is not None else None  # a failed copy: processed again in place
    previous = await _current_previous(session, kb_id, filename, sha)  # newest upload wins
    doc = await document_row(reuse_id, (previous.version + 1) if previous is not None else 1)
    if doc.id != doc_id:
        for c in rows:
            c.document_id = doc.id
    if previous is not None:
        await delete_document(session, previous.id, keep_row=True, commit=False)
        previous.superseded_by = doc.id
    if reuse_id is not None and doc.id == reuse_id:  # drop anything the failed run left behind
        await delete_document(session, reuse_id, keep_row=True, commit=False)
    await session.flush()  # the document row must exist before its chunks
    session.add_all(rows)
    await session.flush()
    for c, ex in extracted:
        try:
            async with session.begin_nested():
                await store_extraction(
                    session, account_id, c, ex, ontology=ontology, embedder=embedder
                )
        except Exception:  # noqa: BLE001 one bad chunk must not lose the whole document
            failed += 1
    if extracted:
        # Vectors for this document's fact sources (query-to-fact retrieval). Local embedding,
        # no model call; it runs under the account lock like the rest of the graph writes.
        from zerolag_knowledge.retrieve.facts import embed_fact_sources

        await embed_fact_sources(session, account_id, embedder, document_id=doc.id)
    doc.graph_failed_chunks, doc.graph_cost_usd = failed, round(cost, 6)
    doc.status, doc.quality, doc.error = "indexed", parsed.quality, None
    doc.effective_date = document_date([d.effective_date for d in drafts])
    if previous is not None and on_supersede is not None:
        hook = on_supersede(session, previous.id, doc.id)
        if inspect.isawaitable(hook):
            await hook
    if before_commit is not None:
        hook = before_commit(session, doc)
        if inspect.isawaitable(hook):
            await hook
    await session.commit()
    from zerolag_knowledge.graph.view import invalidate

    invalidate(account_id)
    return doc


async def _kb_account(session: AsyncSession, kb_id: str) -> str | None:
    return await session.scalar(select(KnowledgeBase.account_id).where(KnowledgeBase.id == kb_id))


async def _current_same(session: AsyncSession, kb_id: str, sha: str) -> Document | None:
    """The current document in the kb with these bytes."""
    return await session.scalar(
        select(Document)
        .where(
            Document.kb_id == kb_id,
            Document.sha256 == sha,
            Document.superseded_by.is_(None),
        )
        .execution_options(populate_existing=True)
    )


async def _current_previous(
    session: AsyncSession, kb_id: str, filename: str, sha: str
) -> Document | None:
    """The current indexed version of this filename with other bytes."""
    return await session.scalar(
        select(Document)
        .where(
            Document.kb_id == kb_id,
            Document.filename == filename,
            Document.superseded_by.is_(None),
            Document.status == "indexed",
            Document.sha256 != sha,
        )
        .order_by(Document.version.desc())
        .execution_options(populate_existing=True)
    )


async def _extract_all(
    rows: list[Chunk],
    doc_title: str,
    *,
    ontology,
    llm,
    extract_model: str | None,
    escalate_model: str | None,
) -> tuple[list, int, float]:
    """Extract every chunk worth it, at most GRAPH_CONCURRENCY calls at once, touching no
    database. Returns ([(chunk, extraction)] in chunk order, failed count, cost)."""
    from zerolag_knowledge.graph.extract import Extraction, extract
    from zerolag_knowledge.graph.skip import doc_repeats, should_skip

    repeats = doc_repeats(rows)
    seen: set[str] = set()
    todo = [c for c in rows if not should_skip(c, doc_repeats=repeats, seen=seen)]
    gate = asyncio.Semaphore(GRAPH_CONCURRENCY)
    kwargs = {"llm": llm, "doc_title": doc_title}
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
    ok = [(c, ex) for c, ex in zip(todo, results, strict=True) if not ex.failed]
    return ok, len(todo) - len(ok), sum(ex.cost_usd for ex in results)
