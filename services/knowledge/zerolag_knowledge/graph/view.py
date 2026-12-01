"""The scope-filtered view of the account graph (design §6.5a).

Nothing here changes the graph: a scope is a set of document ids, and visibility is computed from
provenance at query time.

- a fact is visible if at least one of its sources is in scope, and cites only in-scope sources;
- an entity is visible if at least one of its mentions is in scope, and is named from those;
- an attribute value is visible only if its document is in scope.

`visible_facts` is cached in process, keyed by (account, scope version, account generation). Any
document add, delete or replace in the account bumps the generation (`invalidate`).
"""

from collections import Counter
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag_knowledge.models import AttrValue, Entity, Fact, FactSource, Mention
from zerolag_knowledge.scope import Scope

_generation: dict[str, int] = {}
_cache: dict[tuple[str, str, int], frozenset[str]] = {}


def invalidate(account_id: str) -> None:
    """Forget every cached view of this account (call after its documents change)."""
    _generation[account_id] = _generation.get(account_id, 0) + 1
    for key in [k for k in _cache if k[0] == account_id]:
        del _cache[key]


def generation(account_id: str) -> int:
    return _generation.get(account_id, 0)


async def visible_facts(session: AsyncSession, account_id: str, scope: Scope) -> frozenset[str]:
    """Ids of the facts with at least one source in scope."""
    key = (account_id, scope.version, generation(account_id))
    hit = _cache.get(key)
    if hit is not None:
        return hit
    if not scope.document_ids:
        ids: frozenset[str] = frozenset()
    else:
        ids = frozenset(
            await session.scalars(
                select(FactSource.fact_id)
                .join(Fact, Fact.id == FactSource.fact_id)
                .where(
                    Fact.account_id == account_id,
                    FactSource.document_id.in_(scope.document_ids),
                )
                .distinct()
            )
        )
    if key[2] == generation(account_id):  # not invalidated while we were reading
        _cache[key] = ids
    return ids


@dataclass(frozen=True)
class Citation:
    chunk_id: str
    document_id: str


@dataclass(frozen=True)
class VisibleFact:
    id: str
    relation: str
    source_id: str
    target_id: str
    effective_date: str | None
    citations: tuple[Citation, ...]  # in-scope sources only


async def facts_in_scope(
    session: AsyncSession, account_id: str, scope: Scope, fact_ids=None
) -> list[VisibleFact]:
    """The visible facts (all, or those of `fact_ids`), each citing only its in-scope sources."""
    ids = await visible_facts(session, account_id, scope)
    if fact_ids is not None:
        ids = ids & frozenset(fact_ids)
    if not ids:
        return []
    rows = await session.execute(
        select(Fact, FactSource.chunk_id, FactSource.document_id)
        .join(FactSource, FactSource.fact_id == Fact.id)
        .where(Fact.id.in_(ids), FactSource.document_id.in_(scope.document_ids))
        .order_by(Fact.id, FactSource.document_id, FactSource.chunk_id)
    )
    out: dict[str, tuple[Fact, list[Citation]]] = {}
    for fact, chunk_id, doc_id in rows:
        out.setdefault(fact.id, (fact, []))[1].append(Citation(chunk_id, doc_id))
    return [
        VisibleFact(
            f.id,
            f.relation,
            f.source_id,
            f.target_id,
            f.effective_date.isoformat() if f.effective_date else None,
            tuple(cites),
        )
        for f, cites in out.values()
    ]


async def visible_entities(
    session: AsyncSession, account_id: str, scope: Scope, entity_ids=None
) -> dict[str, str]:
    """{entity id: display name} for entities with an in-scope mention. The name is the most
    common in-scope surface name, so a switched-off document's spelling never shows."""
    if not scope.document_ids:
        return {}
    q = select(Mention.entity_id, Mention.name).where(
        Mention.account_id == account_id, Mention.document_id.in_(scope.document_ids)
    )
    if entity_ids is not None:
        q = q.where(Mention.entity_id.in_(list(entity_ids)))
    names: dict[str, Counter] = {}
    for eid, name in await session.execute(q):
        names.setdefault(eid, Counter())[name] += 1
    return {eid: c.most_common(1)[0][0] for eid, c in names.items()}


@dataclass(frozen=True)
class VisibleValue:
    entity_id: str
    name: str
    value: str
    chunk_id: str
    document_id: str
    effective_date: str | None


async def attr_values_in_scope(
    session: AsyncSession, account_id: str, entity_ids, scope: Scope
) -> list[VisibleValue]:
    """Attribute values of this account's entities whose source document is in scope."""
    ids = list(entity_ids)
    if not ids or not scope.document_ids:
        return []
    rows = await session.scalars(
        select(AttrValue)
        .join(Entity, Entity.id == AttrValue.entity_id)
        .where(
            Entity.account_id == account_id,
            AttrValue.entity_id.in_(ids),
            AttrValue.document_id.in_(scope.document_ids),
        )
        .order_by(AttrValue.entity_id, AttrValue.name, AttrValue.document_id)
    )
    return [
        VisibleValue(
            v.entity_id,
            v.name,
            v.value,
            v.chunk_id,
            v.document_id,
            v.effective_date.isoformat() if v.effective_date else None,
        )
        for v in rows
    ]
