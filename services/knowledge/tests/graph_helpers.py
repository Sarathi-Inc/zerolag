"""Shared helpers for the graph tests (fixture `gsession` is in conftest): documents and chunks
without parsing, hand-built extractions (no model calls)."""

import uuid
from pathlib import Path

import yaml
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag_knowledge.graph import Extraction, FactDraft, Mention
from zerolag_knowledge.models import Chunk, Document, Entity
from zerolag_ontology import load_yaml

ROOT = Path(__file__).resolve().parent.parent
CORPUS = ROOT / "evals" / "corpus1"
WORLD = ROOT / "zerolag_knowledge" / "evals" / "corpus1" / "world.yaml"


def corpus_ontology():
    o, _ = load_yaml((CORPUS / "ontology.yaml").read_text())
    return o


def world() -> dict:
    return yaml.safe_load(WORLD.read_text())


async def make_doc(
    session: AsyncSession, kb_id: str = "kb1", name: str = "doc", chunks: int = 1
) -> tuple[Document, list[Chunk]]:
    doc = Document(
        id=uuid.uuid4().hex,
        kb_id=kb_id,
        title=name,
        filename=f"{name}.md",
        mime="text/markdown",
        sha256=uuid.uuid4().hex,
        size=1,
        status="indexed",
    )
    session.add(doc)
    await session.flush()
    rows = [
        Chunk(
            id=uuid.uuid4().hex,
            document_id=doc.id,
            kb_id=kb_id,
            ordinal=i,
            text=f"{name} chunk {i}",
            unit_kind="section",
        )
        for i in range(chunks)
    ]
    session.add_all(rows)
    await session.commit()
    return doc, rows


def m(type_: str, name: str, attrs=None, **qualifier) -> Mention:
    return Mention(type_, name, dict(attrs or {}), name[:20], dict(qualifier))


def f(relation: str, source: str, target: str, effective: str | None = None) -> FactDraft:
    return FactDraft(relation, source, target, effective)


def ex(mentions, facts=()) -> Extraction:
    return Extraction(mentions=list(mentions), facts=list(facts))


async def entities(session: AsyncSession, type_: str | None = None) -> list[Entity]:
    q = select(Entity).order_by(Entity.name)
    if type_:
        q = q.where(Entity.type == type_)
    return list(await session.scalars(q))


async def count(session: AsyncSession, model) -> int:
    return await session.scalar(select(func.count()).select_from(model))
