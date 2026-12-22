"""A plan's knowledge section on the account: the names the builder sees, the connections a
build makes, and which named bases no longer exist.

Names and counts only: no document text ever leaves here."""

import unicodedata
from collections.abc import Sequence

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.knowledge.models import AgentConnection, KbGroup
from zerolag.knowledge.scope import ensure_agent_kb, scope_for_agent
from zerolag.orgs.access import readable_kb_ids
from zerolag.orgs.models import Department
from zerolag_knowledge.models import Document, KnowledgeBase

NOTE = (
    "Names, levels and ready-document counts only. To add documents, the person uses the "
    "Knowledge page (yours, department and company collections) or the agent's Setup tab "
    "(its own documents)."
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


_RANK = {"yours": 0, "company": 1, "department": 2, "shared": 3}


async def attachable_bases(db: AsyncSession, owner_id: str) -> list[tuple[KnowledgeBase, str]]:
    """The collections the person can attach to their agents (every one they may read), each
    with its origin, in the order a name is matched: their own personal ones, the company's,
    their departments' (by department name, then collection name), then ones shared with them;
    within each by name and id. The origin is "yours", "company", "department:<name>" (a
    department's name can be anything, so it is a plain string) or "shared"."""
    rows = (
        await db.execute(
            select(KnowledgeBase, KbGroup.kb_id, Department.name)
            .outerjoin(KbGroup, KbGroup.kb_id == KnowledgeBase.id)
            .outerjoin(Department, Department.id == KbGroup.department_id)
            .where(KnowledgeBase.id.in_(readable_kb_ids(owner_id)))
        )
    ).all()
    out: list[tuple[tuple, KnowledgeBase, str]] = []
    for kb, group, department in rows:
        if group is not None and department is not None:
            kind, origin = "department", f"department:{department}"
        elif group is not None:
            kind, origin = "company", "company"
        elif kb.account_id == owner_id:
            kind, origin = "yours", "yours"
        else:
            kind, origin = "shared", "shared"
        # Names compare as they match (`_key`), so same-name collections fall back to the id.
        out.append(((_RANK[kind], _key(department or ""), _key(kb.name), kb.id), kb, origin))
    out.sort(key=lambda row: row[0])
    return [(kb, origin) for _, kb, origin in out]


def _level(origin: str) -> str:
    return origin.split(":", 1)[0]


async def list_for_builder(
    db: AsyncSession, owner_id: str, project_id: str, only: Sequence[str] | None = None
) -> dict:
    """The collections the owner can attach (`attachable_bases`, each with its level) and this
    agent's own documents, as names and ready-document counts. `only`: list just the
    collections with these names (a collaborator sees only what the plan already uses)."""
    attachable = await attachable_bases(db, owner_id)
    if only is not None:
        keep = {_key(n) for n in only}
        attachable = [(b, o) for b, o in attachable if _key(b.name) in keep]
    bases = [b for b, _ in attachable]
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
            {"name": b.name, "ready_documents": counts.get(b.id, 0), "level": _level(o)}
            for b, o in attachable
        ],
        "own_ready_documents": counts.get(own, 0) if own else 0,
        "note": NOTE,
    }


async def missing_names(db: AsyncSession, owner_id: str, names: Sequence[str]) -> list[str]:
    """The plan's knowledge names that match none of the collections the owner can attach."""
    if not names:
        return []
    have = {_key(b.name) for b, _ in await attachable_bases(db, owner_id)}
    return [n for n in names if _key(n) not in have]


async def connect_plan(
    db: AsyncSession,
    owner_id: str,
    project_id: str,
    own_documents: bool,
    company_knowledge: Sequence[str],
) -> list[str]:
    """Give the agent what its plan's knowledge section names: its own knowledge base when
    it has own documents, and a connection to each named collection the owner can attach. A
    connection the person switched off stays off. Returns the names that match no collection
    (the build still goes on). The caller commits."""
    if own_documents:
        await ensure_agent_kb(db, owner_id, project_id)
    wanted = {_key(n) for n in company_knowledge}
    # Two collections with the same name: only the first in `attachable_bases` order is
    # connected (the owner's own first; within a level the lowest id: stable across builds).
    first: dict[str, KnowledgeBase] = {}
    for kb, _ in await attachable_bases(db, owner_id):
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
