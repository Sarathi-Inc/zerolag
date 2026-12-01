"""Entity resolution: decide whether a new mention is an entity the account graph already has.

A wrong merge contaminates answers for every agent of the account, so the rules lean towards
keeping two nodes. A merge needs all of:

- the same type (type aliases resolved to the canonical type);
- a name match: normalised name or alias equal, or RapidFuzz `token_set_ratio` >= 92 on the
  qualified names (not when one name is a strict word subset of the other, see `_fuzzy`), or a
  name-embedding cosine >= 0.90;
- no conflict: a differing `qualifier.place` or `qualifier.parent` blocks the merge even when the
  names are equal; when only one side has a place or parent, only the same document or a shared
  attribute counts as context (a co-mention is not enough);
- a shared context signal: the same place or parent, the same document, a shared attribute value,
  or a co-mentioned entity.

If two candidates qualify equally well, nothing is merged (a new entity is made). Value-like types
(Amount, Date, ...) are never merged: each chunk's value is its own node. Every decision is written
to `merge_log`. RapidFuzz is MIT-licensed.
"""

import re
import unicodedata
import uuid
from dataclasses import dataclass, field

from rapidfuzz import fuzz
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag_knowledge.models import AttrValue, Entity, Mention, MergeLog

FUZZY_MIN = 92.0
EMBED_MIN = 0.90
EMBED_CANDIDATES = 5
VALUE_TYPES = frozenset({"Amount", "Date"})
_VALUE_WORDS = re.compile(r"\b(value|quantity)\b", re.IGNORECASE)
_LEGAL = frozenset({"pvt", "private", "ltd", "limited", "llp", "inc", "llc", "corp", "plc"})
# attribute keys that describe the extraction, not the entity
_NOT_CONTEXT = frozenset({"original_type"})

# rule tiers: the stronger name match wins; equal tiers compare the context signal
_TIER = {"exact": 3, "alias": 3, "fuzzy": 2, "embedding": 1}
_SIGNAL = {"place": 4, "parent": 4, "same_document": 3, "attribute": 2, "co_mention": 1}


def normalise(name: str) -> str:
    """Casefolded words, punctuation dropped, trailing legal suffixes (Pvt Ltd, Inc) removed."""
    s = unicodedata.normalize("NFKC", name or "").casefold()
    toks = re.sub(r"[\W_]+", " ", s).split()
    while len(toks) > 1 and toks[-1] in _LEGAL:
        toks.pop()
    return " ".join(toks)


def canonical_type(type_name: str, ontology=None) -> str:
    """The ontology's type name for a type or one of its aliases (case-insensitive)."""
    if ontology is None:
        return type_name
    types = ontology.entity_types
    if type_name in types:
        return type_name
    want = type_name.casefold()
    for name, t in types.items():
        if name.casefold() == want or any(a.casefold() == want for a in t.aliases):
            return name
    return type_name


def is_value_type(type_name: str, ontology=None) -> bool:
    """Amount, Date, and any ontology type whose description calls it a value or quantity."""
    if type_name in VALUE_TYPES:
        return True
    if ontology is not None:
        t = ontology.entity_types.get(type_name)
        if t is not None and _VALUE_WORDS.search(t.description or ""):
            return True
    return False


@dataclass
class MentionIn:
    """One mention to resolve, with the chunk context the rules need."""

    type: str
    name: str
    chunk_id: str
    document_id: str
    qualifier: dict[str, str] = field(default_factory=dict)
    attributes: dict[str, str] = field(default_factory=dict)
    span: str = ""
    co_mentions: frozenset[str] = frozenset()  # normalised names of the chunk's other mentions
    id: str = field(default_factory=lambda: uuid.uuid4().hex)

    @property
    def place(self) -> str | None:
        return normalise(self.qualifier.get("place", "")) or None

    @property
    def parent(self) -> str | None:
        return normalise(self.qualifier.get("parent", "")) or None


def _strict_subset(a: str, b: str) -> bool:
    ta, tb = set(a.split()), set(b.split())
    return ta != tb and (ta <= tb or tb <= ta)


def _fuzzy(a: str, b: str) -> float:
    """token_set_ratio, except that a strict word subset never counts: token_set_ratio scores
    "skyline heights" against "skyline heights pune" (and "... mumbai") at 100, which would merge
    the unqualified name into whichever project came first."""
    if not a or not b or _strict_subset(a, b):
        return 0.0
    return float(fuzz.token_set_ratio(a, b))


@dataclass
class _Candidate:
    id: str
    rule: str
    score: float
    signal: str | None = None


async def _context(
    session: AsyncSession, cand: Entity, m: MentionIn
) -> tuple[str | None, str | None]:
    """(signal, block reason). A differing place or parent blocks; otherwise the strongest
    shared signal, or None."""
    mp, mpar = m.place, m.parent
    if mp and cand.place and mp != cand.place:
        return None, "place_differs"
    if mpar and cand.parent and mpar != cand.parent:
        return None, "parent_differs"
    # one side qualified, the other bare: the bare one may be the other project of that name, so
    # only the strong signals (same document, shared attribute) may merge them
    one_sided = bool(mp) != bool(cand.place) or bool(mpar) != bool(cand.parent)
    if not one_sided:
        if mp and mp == cand.place:
            return "place", None
        if mpar and mpar == cand.parent:
            return "parent", None
    same_doc = await session.scalar(
        select(Mention.id)
        .where(Mention.entity_id == cand.id, Mention.document_id == m.document_id)
        .limit(1)
    )
    if same_doc is not None:
        return "same_document", None
    mine = {
        (k.casefold(), normalise(v))
        for k, v in m.attributes.items()
        if k not in _NOT_CONTEXT and normalise(v)
    }
    if mine:
        rows = await session.execute(
            select(AttrValue.name, AttrValue.value).where(AttrValue.entity_id == cand.id)
        )
        if any((n.casefold(), normalise(v)) in mine for n, v in rows):
            return "attribute", None
    if one_sided:
        return None, "one_sided_qualifier"
    if m.co_mentions:
        theirs = Mention.__table__.alias("theirs")
        other = Mention.__table__.alias("other")
        names = await session.scalars(
            select(Entity.norm_name)
            .select_from(theirs)
            .join(other, other.c.chunk_id == theirs.c.chunk_id)
            .join(Entity, Entity.id == other.c.entity_id)
            .where(
                theirs.c.entity_id == cand.id,
                other.c.entity_id != cand.id,
                theirs.c.chunk_id != m.chunk_id,
                Entity.is_value.is_(False),
            )
            .distinct()
        )
        if set(names) & m.co_mentions:
            return "co_mention", None
    return None, "no_context"


def _log(session, account_id, entity_id, m: MentionIn, rule, score=0.0, signal=None) -> None:
    session.add(
        MergeLog(
            id=uuid.uuid4().hex,
            account_id=account_id,
            entity_id=entity_id,
            mention_id=m.id,
            mention=m.name,
            document_id=m.document_id,
            rule=rule,
            score=float(score),
            signal=signal,
        )
    )


async def new_value_entity(session: AsyncSession, account_id: str, m: MentionIn) -> str:
    """Values are never merged by name: each gets its own node."""
    e = Entity(
        id=uuid.uuid4().hex,
        account_id=account_id,
        type=m.type,
        name=m.name,
        norm_name=normalise(m.name),
        aliases=[],
        place=m.place,
        parent=m.parent,
        is_value=True,
    )
    session.add(e)
    _log(session, account_id, e.id, m, "value")
    await session.flush()
    return e.id


async def resolve(
    session: AsyncSession,
    account_id: str,
    mention: MentionIn,
    *,
    embedder=None,
    ontology=None,
) -> str:
    """The entity id for `mention`: an existing entity when the rules allow a merge, otherwise a
    new one. Writes the entity (if new) and a merge_log row; the caller writes the Mention."""
    m = mention
    m.type = canonical_type(m.type, ontology)
    if is_value_type(m.type, ontology):
        return await new_value_entity(session, account_id, m)
    norm = normalise(m.name)
    await session.flush()
    rows = list(
        await session.scalars(
            select(Entity).where(
                Entity.account_id == account_id,
                Entity.type == m.type,
                Entity.is_value.is_(False),
            )
        )
    )
    by_id = {e.id: e for e in rows}
    matched: dict[str, _Candidate] = {}
    for e in rows:
        if norm and norm == e.norm_name:
            matched[e.id] = _Candidate(e.id, "exact", 100.0)
        elif norm and norm in (e.aliases or []):
            matched[e.id] = _Candidate(e.id, "alias", 100.0)
        else:
            best = max((_fuzzy(norm, n) for n in [e.norm_name, *(e.aliases or [])]), default=0.0)
            if best >= FUZZY_MIN:
                matched[e.id] = _Candidate(e.id, "fuzzy", best)

    vector = None
    if embedder is not None:
        vector = embedder.embed_docs([m.name])[0]
        dist = Entity.embedding.cosine_distance(vector)
        near = await session.execute(
            select(Entity.id, dist)
            .where(
                Entity.account_id == account_id,
                Entity.type == m.type,
                Entity.is_value.is_(False),
                Entity.embedding.is_not(None),
            )
            .order_by(dist)
            .limit(EMBED_CANDIDATES)
        )
        for eid, d in near:
            cos = 1.0 - float(d)
            if cos >= EMBED_MIN and eid not in matched:
                matched[eid] = _Candidate(eid, "embedding", cos)

    qualified: list[_Candidate] = []
    reasons: list[str] = []
    for c in matched.values():
        signal, reason = await _context(session, by_id[c.id], m)
        if signal is None:
            reasons.append(reason or "no_context")
            continue
        c.signal = signal
        qualified.append(c)

    if qualified:
        qualified.sort(key=lambda c: (_TIER[c.rule], _SIGNAL[c.signal], c.score), reverse=True)
        top = qualified[0]
        tied = len(qualified) > 1 and (
            _TIER[qualified[1].rule],
            _SIGNAL[qualified[1].signal],
        ) == (_TIER[top.rule], _SIGNAL[top.signal])
        if not tied:
            e = by_id[top.id]
            if norm and norm != e.norm_name and norm not in (e.aliases or []):
                e.aliases = [*(e.aliases or []), norm]
            e.place = e.place or m.place
            e.parent = e.parent or m.parent
            _log(session, account_id, e.id, m, top.rule, top.score, top.signal)
            await session.flush()
            return e.id
        rule = "new_ambiguous"
        signal = ",".join(sorted(c.id for c in qualified))
    elif matched:
        rule, signal = "new_blocked", ",".join(sorted(set(reasons)))
    else:
        rule, signal = "new", None

    e = Entity(
        id=uuid.uuid4().hex,
        account_id=account_id,
        type=m.type,
        name=m.name,
        norm_name=norm,
        aliases=[],
        place=m.place,
        parent=m.parent,
        is_value=False,
        embedding=vector,
    )
    session.add(e)
    _log(session, account_id, e.id, m, rule, 0.0, signal)
    await session.flush()
    return e.id
