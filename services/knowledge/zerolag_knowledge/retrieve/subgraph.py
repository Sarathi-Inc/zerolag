"""The scope's visible subgraph, loaded once per scope version and cached in process.

Everything comes from in-scope provenance only (design §6.5a): facts with an in-scope source
(each citing only in-scope chunks), entities with an in-scope mention, named by their in-scope
surface names (never `Entity.name` or `Entity.aliases`, which may come from other documents).
"""

from collections import Counter, OrderedDict
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag_knowledge.graph.resolve import normalise
from zerolag_knowledge.graph.view import VisibleFact, facts_in_scope, generation
from zerolag_knowledge.models import Entity, Mention
from zerolag_knowledge.retrieve.ppr import Adjacency, build_adjacency
from zerolag_knowledge.scope import Scope

CACHE_SIZE = 32
SYNONYM_GROUP_MAX = 20  # larger same-name groups are generic words, not one thing


@dataclass(frozen=True)
class ScopeGraph:
    names: dict[str, str]  # entity id -> most common in-scope surface name
    surface: dict[str, frozenset[str]]  # entity id -> every in-scope surface name
    types: dict[str, str]
    values: frozenset[str]  # value-like entities (Amount, Date, ...)
    chunks_of: dict[str, frozenset[str]]  # entity id -> in-scope chunks mentioning it
    facts: list[VisibleFact]
    adjacency: Adjacency


def synonyms(names, types, values, quals) -> list[tuple[str, str]]:
    """Synonymy edges, as HippoRAG 2 adds between similar phrase nodes: two visible entities of
    the same type sharing a normalised in-scope surface name, unless their in-scope qualifiers
    name different places or parents. These are soft PPR edges, never merges. Value nodes
    (one per chunk by design) are left out."""
    groups: dict[tuple[str, str], set[str]] = {}
    for eid, counter in names.items():
        if eid in values:
            continue
        for n in counter:
            key = (types[eid], normalise(n))
            if key[1]:
                groups.setdefault(key, set()).add(eid)

    def clash(a: str, b: str) -> bool:
        qa, qb = quals.get(a, {}), quals.get(b, {})
        return any(qa.get(k) and qb.get(k) and not (qa[k] & qb[k]) for k in ("place", "parent"))

    edges: set[tuple[str, str]] = set()
    for members in groups.values():
        if len(members) < 2 or len(members) > SYNONYM_GROUP_MAX:
            continue
        ordered = sorted(members)
        for i, a in enumerate(ordered):
            for b in ordered[i + 1 :]:
                if not clash(a, b):
                    edges.add((a, b))
    return sorted(edges)


_cache: "OrderedDict[tuple[str, str, int], ScopeGraph]" = OrderedDict()


def clear_cache() -> None:
    _cache.clear()


async def load_scope_graph(session: AsyncSession, account_id: str, scope: Scope) -> ScopeGraph:
    key = (account_id, scope.version, generation(account_id))
    hit = _cache.get(key)
    if hit is not None:
        _cache.move_to_end(key)
        return hit
    names: dict[str, Counter] = {}
    types: dict[str, str] = {}
    values: set[str] = set()
    chunks_of: dict[str, set[str]] = {}
    mentions: list[tuple[str, str]] = []
    quals: dict[str, dict[str, set[str]]] = {}
    facts: list[VisibleFact] = []
    if scope.document_ids:
        rows = await session.execute(
            select(
                Mention.entity_id,
                Mention.chunk_id,
                Mention.name,
                Entity.type,
                Entity.is_value,
                Mention.qualifier,
            )
            .join(Entity, Entity.id == Mention.entity_id)
            .where(
                Mention.account_id == account_id,
                Entity.account_id == account_id,
                Mention.document_id.in_(scope.document_ids),
            )
            .order_by(Mention.entity_id, Mention.chunk_id)
        )
        for eid, cid, name, etype, is_value, qualifier in rows:
            names.setdefault(eid, Counter())[name] += 1
            q = quals.setdefault(eid, {"place": set(), "parent": set()})
            for k in ("place", "parent"):
                if isinstance(qualifier, dict) and qualifier.get(k):
                    q[k].add(normalise(str(qualifier[k])))
            types[eid] = etype
            if is_value:
                values.add(eid)
            chunks_of.setdefault(eid, set()).add(cid)
            mentions.append((eid, cid))
        facts = await facts_in_scope(session, account_id, scope)
    graph = ScopeGraph(
        names={e: c.most_common(1)[0][0] for e, c in names.items()},
        surface={e: frozenset(c) for e, c in names.items()},
        types=types,
        values=frozenset(values),
        chunks_of={e: frozenset(c) for e, c in chunks_of.items()},
        facts=facts,
        adjacency=build_adjacency(
            ((f.source_id, f.target_id, len(f.citations)) for f in facts),
            mentions,
            synonyms(names, types, values, quals),
        ),
    )
    if key[2] == generation(account_id):  # not invalidated while reading
        _cache[key] = graph
        while len(_cache) > CACHE_SIZE:
            _cache.popitem(last=False)
    return graph
