"""Writing extractions into the account graph, and deleting a document's contribution.

Every mention, fact source and attribute value carries its chunk and document, so the view can
filter by scope and a delete removes exactly what a document added (design §6.5a).
"""

import uuid
from collections import Counter
from dataclasses import dataclass
from datetime import date

from sqlalchemy import any_, delete, exists, func, literal, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag_knowledge.graph.extract import Extraction
from zerolag_knowledge.graph.resolve import (
    MentionIn,
    canonical_type,
    is_value_type,
    new_value_entity,
    normalise,
    resolve,
)
from zerolag_knowledge.graph.view import invalidate
from zerolag_knowledge.models import (
    AttrValue,
    Chunk,
    Document,
    Entity,
    Fact,
    FactSource,
    KnowledgeBase,
    Mention,
    MergeLog,
)

PART_OF = "part_of"


@dataclass
class StoreResult:
    mentions: int = 0
    facts: int = 0
    skipped_facts: int = 0


def _iso_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


async def lock_account(session: AsyncSession, account_id: str) -> None:
    """Serialise graph writes per account until this transaction ends. Resolution reads then
    creates entities, so two writers in one account could otherwise both create the same entity.
    Re-entrant within a transaction; hold it only for short, model-free transactions."""
    await session.execute(select(func.pg_advisory_xact_lock(func.hashtext(account_id))))


async def account_of_document(session: AsyncSession, document_id: str) -> str | None:
    return await session.scalar(
        select(KnowledgeBase.account_id)
        .join(Document, Document.kb_id == KnowledgeBase.id)
        .where(Document.id == document_id)
    )


async def _add_fact(
    session: AsyncSession,
    account_id: str,
    relation: str,
    source_id: str,
    target_id: str,
    effective: date | None,
    chunk: Chunk,
    attributes: dict | None = None,
) -> str:
    """The fact (found or created) with this chunk added as a source."""
    fid = await session.scalar(
        pg_insert(Fact)
        .values(
            id=uuid.uuid4().hex,
            account_id=account_id,
            relation=relation,
            source_id=source_id,
            target_id=target_id,
            effective_date=effective,
        )
        .on_conflict_do_nothing()
        .returning(Fact.id)
    )
    if fid is None:
        fid = await session.scalar(
            select(Fact.id).where(
                Fact.account_id == account_id,
                Fact.relation == relation,
                Fact.source_id == source_id,
                Fact.target_id == target_id,
                Fact.effective_date.is_not_distinct_from(effective),
            )
        )
    await session.execute(
        pg_insert(FactSource)
        .values(
            fact_id=fid,
            chunk_id=chunk.id,
            document_id=chunk.document_id,
            attributes=attributes or {},
        )
        .on_conflict_do_nothing()
    )
    return fid


async def store_extraction(
    session: AsyncSession,
    account_id: str,
    chunk: Chunk,
    extraction: Extraction,
    *,
    ontology=None,
    embedder=None,
) -> StoreResult:
    """Resolve the chunk's mentions into the account graph and record every piece of provenance.
    Flushes; the caller commits."""
    result = StoreResult()
    await lock_account(session, account_id)
    # one mention per (type, normalised name) within the chunk; attributes merged
    merged: dict[tuple[str, str], MentionIn] = {}
    for m in extraction.mentions:
        t = canonical_type(m.type, ontology)
        key = (t, normalise(m.name))
        if not key[1]:
            continue
        if key in merged:
            merged[key].attributes = {**m.attributes, **merged[key].attributes}
            continue
        merged[key] = MentionIn(
            type=t,
            name=m.name,
            chunk_id=chunk.id,
            document_id=chunk.document_id,
            qualifier=dict(m.qualifier or {}),
            attributes=dict(m.attributes or {}),
            span=m.span or "",
        )
    named = {k[1] for k in merged if not is_value_type(k[0], ontology)}
    for (_t, n), mi in merged.items():
        mi.co_mentions = frozenset(named - {n})

    # top-level entities first, so a dependent's parent is already resolved in this chunk
    order = sorted(merged.values(), key=lambda mi: mi.parent is not None)
    by_name: dict[str, set[str]] = {}  # normalised surface name -> entity ids in this chunk
    by_norm: dict[str, str] = {}  # normalised name -> entity id (named entities only)
    resolved: list[tuple[MentionIn, str]] = []
    for mi in order:
        eid = (
            await new_value_entity(session, account_id, mi)
            if is_value_type(mi.type, ontology)
            else await resolve(session, account_id, mi, embedder=embedder, ontology=ontology)
        )
        session.add(
            Mention(
                id=mi.id,
                account_id=account_id,
                entity_id=eid,
                chunk_id=chunk.id,
                document_id=chunk.document_id,
                name=mi.name,
                span=mi.span,
                qualifier=mi.qualifier,
            )
        )
        session.add_all(
            AttrValue(
                id=uuid.uuid4().hex,
                entity_id=eid,
                name=k,
                value=v,
                chunk_id=chunk.id,
                document_id=chunk.document_id,
            )
            for k, v in mi.attributes.items()
        )
        by_name.setdefault(normalise(mi.name), set()).add(eid)
        if not is_value_type(mi.type, ontology):
            by_norm.setdefault(normalise(mi.name), eid)
        resolved.append((mi, eid))
        result.mentions += 1
    await session.flush()

    # dependent -> parent links, sourced from this chunk
    for mi, eid in resolved:
        if mi.parent is None or is_value_type(mi.type, ontology):
            continue
        parent_id = by_norm.get(mi.parent)
        if parent_id is None:
            parent_id = await _parent_elsewhere(session, account_id, mi.parent)
            if parent_id is None:
                continue
            # the chunk names the parent in its qualifier: record that as a mention here, so the
            # parent's visibility (and name) follow this chunk's document like everything else
            pm = MentionIn(
                type="",
                name=mi.qualifier.get("parent", ""),
                chunk_id=chunk.id,
                document_id=chunk.document_id,
            )
            session.add(
                Mention(
                    id=pm.id,
                    account_id=account_id,
                    entity_id=parent_id,
                    chunk_id=chunk.id,
                    document_id=chunk.document_id,
                    name=pm.name,
                    span="",
                    qualifier={},
                )
            )
            session.add(
                MergeLog(
                    id=uuid.uuid4().hex,
                    account_id=account_id,
                    entity_id=parent_id,
                    mention_id=pm.id,
                    mention=pm.name,
                    document_id=chunk.document_id,
                    rule="parent_link",
                    score=100.0,
                    signal=None,
                )
            )
            by_norm[mi.parent] = parent_id
            await session.flush()
        if parent_id != eid:
            await _add_fact(session, account_id, PART_OF, eid, parent_id, None, chunk)
            result.facts += 1

    for f in extraction.facts:
        s = by_name.get(normalise(f.source_name), set())
        o = by_name.get(normalise(f.target_name), set())
        if len(s) != 1 or len(o) != 1:
            result.skipped_facts += 1
            continue
        await _add_fact(
            session,
            account_id,
            f.relation,
            next(iter(s)),
            next(iter(o)),
            _iso_date(f.effective_date),
            chunk,
            dict(f.attributes or {}),
        )
        result.facts += 1
    await session.flush()
    return result


async def _parent_elsewhere(session: AsyncSession, account_id: str, norm: str) -> str | None:
    """The one named entity of the account with this normalised name or alias; None if none or
    several (an ambiguous parent is not linked)."""
    ids = list(
        await session.scalars(
            select(Entity.id)
            .where(
                Entity.account_id == account_id,
                Entity.is_value.is_(False),
                (Entity.norm_name == norm) | (literal(norm) == any_(Entity.aliases)),
            )
            .limit(2)
        )
    )
    return ids[0] if len(ids) == 1 else None


async def delete_document(
    session: AsyncSession,
    document_id: str,
    *,
    keep_row: bool = False,
    commit: bool = True,
) -> None:
    """Remove everything the document contributed: chunks, mentions, fact sources, attribute
    values and merge-log rows; then garbage-collect facts with no sources left and entities with
    no mentions left, and rebuild the surviving entities' names and aliases from what remains.
    `keep_row` keeps the documents row (a superseded version). One transaction."""
    account_id = await account_of_document(session, document_id)
    if account_id is not None:
        await lock_account(session, account_id)
    await session.flush()
    touched_entities = set(
        await session.scalars(
            select(Mention.entity_id).where(Mention.document_id == document_id).distinct()
        )
    )
    touched_entities |= set(
        await session.scalars(
            select(AttrValue.entity_id).where(AttrValue.document_id == document_id).distinct()
        )
    )
    touched_facts = set(
        await session.scalars(
            select(FactSource.fact_id).where(FactSource.document_id == document_id).distinct()
        )
    )
    await session.execute(delete(AttrValue).where(AttrValue.document_id == document_id))
    await session.execute(delete(FactSource).where(FactSource.document_id == document_id))
    await session.execute(delete(Mention).where(Mention.document_id == document_id))
    await session.execute(delete(MergeLog).where(MergeLog.document_id == document_id))
    await session.execute(delete(Chunk).where(Chunk.document_id == document_id))

    if touched_facts:
        await session.execute(
            delete(Fact).where(
                Fact.id.in_(touched_facts),
                ~exists().where(FactSource.fact_id == Fact.id),
            )
        )
    if touched_entities:
        # facts on a removed entity go with it (FK cascade)
        await session.execute(
            delete(Entity).where(
                Entity.id.in_(touched_entities),
                ~exists().where(Mention.entity_id == Entity.id),
            )
        )
        await _rebuild_entities(session, touched_entities)
    if not keep_row:
        await session.execute(delete(Document).where(Document.id == document_id))
    if not commit:
        await session.flush()  # the caller commits, then invalidates
        return
    await session.commit()
    if account_id is not None:
        invalidate(account_id)


async def _rebuild_entities(session: AsyncSession, entity_ids: set[str]) -> None:
    """Names, aliases, place and parent of surviving entities, from their remaining mentions
    only, so nothing a deleted document said survives in them."""
    # ordered by mention id: Counter.most_common keeps first-seen order on ties, so a tie goes to
    # the lowest mention id and the result is deterministic
    rows = await session.execute(
        select(Mention.entity_id, Mention.name, Mention.qualifier)
        .where(Mention.entity_id.in_(entity_ids))
        .order_by(Mention.id)
    )
    names: dict[str, Counter] = {}
    places: dict[str, Counter] = {}
    parents: dict[str, Counter] = {}
    for eid, name, qual in rows:
        qual = qual or {}
        names.setdefault(eid, Counter())[name] += 1
        place, parent = normalise(qual.get("place", "")), normalise(qual.get("parent", ""))
        c = places.setdefault(eid, Counter())
        if place:
            c[place] += 1
        c = parents.setdefault(eid, Counter())
        if parent:
            c[parent] += 1

    def top(counter: Counter) -> str | None:
        return counter.most_common(1)[0][0] if counter else None

    for e in await session.scalars(select(Entity).where(Entity.id.in_(list(names)))):
        name = top(names[e.id])
        norms = {normalise(n) for n in names[e.id]}
        if normalise(name) != e.norm_name:
            e.embedding = None  # it embedded a name that is gone
        e.name, e.norm_name = name, normalise(name)
        e.aliases = sorted(norms - {e.norm_name})
        e.place, e.parent = top(places[e.id]), top(parents[e.id])
    await session.flush()
