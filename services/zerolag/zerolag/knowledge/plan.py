"""A plan's knowledge section on the account: the names the builder sees, the connections a
build makes, and which named bases no longer exist.

Names and counts only: no document text ever leaves here."""

import unicodedata
from collections.abc import Sequence

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.knowledge.models import AgentConnection
from zerolag.knowledge.scope import ensure_agent_kb, scope_for_agent
from zerolag_knowledge.models import Document, KnowledgeBase

NOTE = (
    "Names and ready-document counts only. To add documents, the person uses the Knowledge "
    "page (company knowledge) or the agent's Setup tab (its own documents)."
)


def _key(name: str) -> str:
    """How names match: Unicode-normalised (NFKC), case and outer spaces ignored."""
    return unicodedata.normalize("NFKC", name).strip().casefold()


name_key = _key  # the same matching, for the builder's tools


async def _ready_counts(db: AsyncSession, kb_ids: Sequence[str]) -> dict[str, int]:
    if not kb_ids:
        return {}
    rows = await db.execute(
        select(Document.kb_id, func.count())
        .where(
            Document.kb_id.in_(kb_ids),
            Document.status == "indexed",
            Document.superseded_by.is_(None),
        )
        .group_by(Document.kb_id)
    )
    return {kb_id: n for kb_id, n in rows.all()}


async def _company_bases(db: AsyncSession, owner_id: str) -> list[KnowledgeBase]:
    return list(
        await db.scalars(
            select(KnowledgeBase)
            .where(KnowledgeBase.account_id == owner_id, KnowledgeBase.level == "company")
            .order_by(KnowledgeBase.name, KnowledgeBase.id)
        )
    )


async def list_for_builder(
    db: AsyncSession, owner_id: str, project_id: str, only: Sequence[str] | None = None
) -> dict:
    """The owner's company knowledge bases and this agent's own documents, as names and
    ready-document counts. Only the owner's rows are read. `only`: list just the company
    bases with these names (a collaborator sees only what the plan already uses)."""
    bases = await _company_bases(db, owner_id)
    if only is not None:
        keep = {_key(n) for n in only}
        bases = [b for b in bases if _key(b.name) in keep]
    own = await db.scalar(
        select(KnowledgeBase.id).where(
            KnowledgeBase.account_id == owner_id,
            KnowledgeBase.level == "agent",
            KnowledgeBase.agent_id == project_id,
        )
    )
    counts = await _ready_counts(db, [b.id for b in bases] + ([own] if own else []))
    return {
        "company_knowledge": [
            {"name": b.name, "ready_documents": counts.get(b.id, 0)} for b in bases
        ],
        "own_ready_documents": counts.get(own, 0) if own else 0,
        "note": NOTE,
    }


async def missing_names(db: AsyncSession, owner_id: str, names: Sequence[str]) -> list[str]:
    """The plan's company knowledge names that match none of the owner's bases."""
    if not names:
        return []
    have = {_key(b.name) for b in await _company_bases(db, owner_id)}
    return [n for n in names if _key(n) not in have]


async def connect_plan(
    db: AsyncSession,
    owner_id: str,
    project_id: str,
    own_documents: bool,
    company_knowledge: Sequence[str],
) -> list[str]:
    """Give the agent what its plan's knowledge section names: its own knowledge base when
    it has own documents, and a connection to each named company base of the owner's. A
    connection the person switched off stays off. Returns the names that match no base (the
    build still goes on). The caller commits."""
    if own_documents:
        await ensure_agent_kb(db, owner_id, project_id)
    wanted = {_key(n) for n in company_knowledge}
    # Two bases with the same name: only the first is connected (bases have no creation
    # time, so "first" is the lowest id: stable across builds).
    first: dict[str, KnowledgeBase] = {}
    for kb in await _company_bases(db, owner_id):
        first.setdefault(_key(kb.name), kb)
    for key, kb in first.items():
        if key in wanted:
            await db.execute(
                insert(AgentConnection)
                .values(agent_id=project_id, kb_id=kb.id, enabled=True)
                .on_conflict_do_nothing(index_elements=["agent_id", "kb_id"])
            )
    await db.flush()
    return await missing_names(db, owner_id, company_knowledge)


async def has_ready_documents(db: AsyncSession, project_id: str) -> bool:
    """Whether the agent's scope (own switched-on documents plus connected bases) has any
    indexed document."""
    return bool((await scope_for_agent(db, project_id)).document_ids)
