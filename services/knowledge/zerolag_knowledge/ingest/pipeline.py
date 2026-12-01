import asyncio
import hashlib
import mimetypes
import uuid
from pathlib import Path

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag_knowledge.ingest.chunk import chunk
from zerolag_knowledge.ingest.embed import Embedder
from zerolag_knowledge.ingest.parse import ParseError, parse
from zerolag_knowledge.models import Chunk, Document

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
) -> Document:
    """Parse, chunk, embed and store one file. Commits.

    Same sha256 in the kb: the existing document comes back untouched (unless it had failed,
    in which case it is processed again in place). Same filename with new content: a new
    version; the old version's chunks are deleted and it is marked superseded, in the same
    transaction that stores the new chunks.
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

    if previous is not None:
        await session.execute(delete(Chunk).where(Chunk.document_id == previous.id))
        previous.superseded_by = doc.id
    await session.flush()  # the document row must exist before its chunks
    session.add_all(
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
    )
    doc.status, doc.quality, doc.error = "indexed", parsed.quality, None
    await session.commit()
    return doc
