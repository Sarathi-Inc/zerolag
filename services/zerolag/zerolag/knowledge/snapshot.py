"""A knowledge snapshot: an agent's documents, packed for its download.

The agent's current checklist scope (`scope_for_agent`), as the three files of
`zerolag.tools.knowledge_local` (which the downloaded agent searches in-process). The stored
chunk embeddings are reused, never recomputed. A snapshot over 1 GB is refused; over 200 MB
it is marked large, so the download can say so.

The manifest's `cosine_floor` stands in for Zerolag's reranker floor standalone: the off-topic
probe questions (the knowledge package's `retrieve/probes.txt`, the same ones that calibrate
the reranker floor) are embedded as queries, and the 95th percentile of their best cosine
against this snapshot is the bar a passage's cosine must reach (or it must match a word)."""

import asyncio
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from importlib import resources

import numpy as np
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.knowledge.scope import scope_for_agent
from zerolag.tools import knowledge_local
from zerolag_knowledge.models import Chunk, Document

LARGE_BYTES = 200 * 1024 * 1024
MAX_BYTES = 1024 * 1024 * 1024
TOO_LARGE = (
    "This agent's documents are too large to download with it (over 1 GB). Switch some "
    "documents off for this agent, then download it again."
)
FORMAT = 1


def probe_questions() -> list[str]:
    text = (resources.files("zerolag_knowledge.retrieve") / "probes.txt").read_text("utf-8")
    return [line.strip() for line in text.splitlines() if line.strip()]


class SnapshotTooLarge(Exception):
    """The snapshot would pass MAX_BYTES; the message is a plain sentence."""


@dataclass
class SnapshotFiles:
    files: dict[str, bytes] = field(default_factory=dict)  # file name -> content
    documents: int = 0
    chunks: int = 0

    @property
    def size(self) -> int:
        return sum(len(b) for b in self.files.values())

    @property
    def large(self) -> bool:
        return self.size > LARGE_BYTES


def _estimate(count: int, text_chars: int) -> int:
    """A cheap upper bound before anything is loaded: the vectors plus the raw text."""
    return count * knowledge_local.DIMENSIONS * 4 + text_chars


async def export_snapshot(
    db: AsyncSession,
    project_id: str,
    *,
    embed_query: Callable[[str], Sequence[float]] | None = None,
) -> SnapshotFiles:
    """The agent's switched-on documents as snapshot files. Raises SnapshotTooLarge.

    `embed_query` (Zerolag's embedder: question -> vector, the query prefix its own) embeds the
    probe questions for `cosine_floor`; without it the manifest has none (word matches only)."""
    scope = await scope_for_agent(db, project_id)
    ids = sorted(scope.document_ids)
    rows: list[dict] = []
    vectors: list = []
    documents: list[dict] = []
    if ids:
        count, chars = (
            await db.execute(
                select(
                    func.count(Chunk.id),
                    func.coalesce(
                        func.sum(
                            func.octet_length(Chunk.text)
                            + func.octet_length(func.coalesce(Chunk.header, ""))
                        ),
                        0,
                    ),
                ).where(Chunk.document_id.in_(ids))
            )
        ).one()
        if _estimate(int(count), int(chars)) > MAX_BYTES:
            raise SnapshotTooLarge(TOO_LARGE)
        result = await db.execute(
            select(
                Document.id,
                Document.title,
                Document.effective_date,
                Chunk.text,
                Chunk.header,
                Chunk.unit_label,
                Chunk.page,
                Chunk.effective_date,
                Chunk.embedding,
            )
            .join(Document, Document.id == Chunk.document_id)
            .where(Chunk.document_id.in_(ids))
            .order_by(Document.title, Document.id, Chunk.ordinal, Chunk.id)
        )
        last = None
        for doc_id, title, doc_date, text, header, unit, page, eff, embedding in result.all():
            if doc_id != last:
                last = doc_id
                documents.append(
                    {
                        "title": title,
                        "effective_date": doc_date.isoformat() if doc_date else None,
                        "chunks": 0,
                    }
                )
            documents[-1]["chunks"] += 1
            rows.append(
                {
                    "text": text,
                    "header": header,
                    "document": title,
                    "unit": unit,
                    "page": page,
                    "effective_date": eff.isoformat() if eff else None,
                }
            )
            # A chunk without an embedding (none expected) matches by keywords only.
            vectors.append(
                [0.0] * knowledge_local.DIMENSIONS if embedding is None else list(embedding)
            )
    array = np.asarray(vectors, dtype=np.float32).reshape(len(rows), knowledge_local.DIMENSIONS)
    norms = np.linalg.norm(array, axis=1)
    array = array / np.where(norms == 0, 1.0, norms)[:, None]
    floor = None
    if rows and embed_query is not None:
        probes = await asyncio.to_thread(lambda: [embed_query(q) for q in probe_questions()])
        floor = knowledge_local.cosine_floor(array, probes)
    manifest = {
        "format": FORMAT,
        "embed_model": knowledge_local.EMBED_MODEL,
        "dimensions": knowledge_local.DIMENSIONS,
        "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "documents": documents,
        "counts": {"documents": len(documents), "chunks": len(rows)},
        "cosine_floor": floor,
    }
    out = SnapshotFiles(
        files=knowledge_local.pack_snapshot(rows, array, manifest),
        documents=len(documents),
        chunks=len(rows),
    )
    if out.size > MAX_BYTES:
        raise SnapshotTooLarge(TOO_LARGE)
    return out
