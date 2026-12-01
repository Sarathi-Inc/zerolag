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
  or a co-mentioned entity. Exception (`unique_name`): an exact name or alias of at least two
  words, on a top-level type other than Person, with no qualifier on either side, merges without
  a signal when exactly one entity of that type has that name;
- for fuzzy and embedding matches, no distinguishing token: names that differ in a number
  ("2 BHK" / "3 BHK"), in a known place ("... Pune" / "... Mumbai") or in the leaf after "·"
  never merge (`distinguishing`).

If two candidates qualify equally well, nothing is merged (a new entity is made). Value-like types
(Amount, Date, ...) are never merged: each chunk's value is its own node. Every decision is written
to `merge_log`. RapidFuzz is MIT-licensed.
"""

import re
import unicodedata
import uuid
from dataclasses import dataclass, field

from rapidfuzz import fuzz
from sqlalchemy import func, select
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
_SIGNAL = {
    "place": 4,
    "parent": 4,
    "same_document": 3,
    "attribute": 2,
    "co_mention": 1,
    "unique_name": 0,
}
PLACE_TYPE = "Place"
# types never merged on a unique name alone: two people can share a name
_NO_UNIQUE_NAME = frozenset({"Person"})
_DIGIT = re.compile(r"\d")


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


def _leaf(raw: str | None, norm: str, parent: str | None) -> str | None:
    """The part of a dependent's name after its parent: "2 bhk" in "Skyline Heights Pune · 2 BHK"."""
    if raw and "·" in raw:
        return normalise(raw.rsplit("·", 1)[1]) or None
    if parent and norm.startswith(parent + " "):
        return norm[len(parent) + 1 :] or None
    return None


def same_place(a: str | None, b: str | None) -> bool:
    """Equal, or one inside the other ("assagao goa" and "goa"): the same place at two
    granularities."""
    if not a or not b:
        return False
    ta, tb = set(a.split()), set(b.split())
    return ta <= tb or tb <= ta


def _place_in(norm: str, places: frozenset[str]) -> str | None:
    """The longest known place named inside a normalised name, if any."""
    padded = f" {norm} "
    found = [p for p in places if f" {p} " in padded]
    return max(found, key=len) if found else None


def distinguishing(
    a: str,
    b: str,
    places: frozenset[str],
    *,
    raw_a: str | None = None,
    raw_b: str | None = None,
    parent_a: str | None = None,
    parent_b: str | None = None,
) -> str | None:
    """Why two different names must stay apart however similar they look, or None. Siblings
    ("· 2 BHK" vs "· 3 BHK", "Tower 1" vs "Tower 2") differ in a number; same-name projects in two
    cities differ in a place; dependents of one parent differ in their leaf ("· 1 BHK" vs
    "· 1 BHK Compact")."""
    ta, tb = set(a.split()), set(b.split())
    if {t for t in ta if _DIGIT.search(t)} != {t for t in tb if _DIGIT.search(t)}:
        return "number_differs"
    place_tokens = {t for p in places for t in p.split()}
    if (ta ^ tb) & place_tokens:
        return "place_token_differs"
    la, lb = _leaf(raw_a, a, parent_a), _leaf(raw_b, b, parent_b)
    if la is not None and lb is not None and la != lb:
        return "leaf_differs"
    return None


async def known_places(session: AsyncSession, account_id: str) -> frozenset[str]:
    """Normalised place names the account knows: qualifier places and Place entities."""
    qualified = await session.scalars(
        select(Entity.place)
        .where(Entity.account_id == account_id, Entity.place.is_not(None))
        .distinct()
    )
    named = await session.scalars(
        select(Entity.norm_name)
        .where(Entity.account_id == account_id, Entity.type == PLACE_TYPE)
        .distinct()
    )
    return frozenset(p for p in [*qualified, *named] if p)


@dataclass
class _Candidate:
    id: str
    rule: str
    score: float
    signal: str | None = None


async def _context(
    session: AsyncSession, cand: Entity, m: MentionIn, places: frozenset[str] = frozenset()
) -> tuple[str | None, str | None]:
    """(signal, block reason). A differing place or parent blocks; otherwise the strongest
    shared signal, or None. A place is the qualifier's or, failing that, a known place named in
    the name itself ("Orchid Square Bengaluru" is in Bengaluru)."""
    mp = m.place or _place_in(normalise(m.name), places)
    cp = cand.place or _place_in(cand.norm_name, places)
    mpar = m.parent
    if mp and cp and not same_place(mp, cp):
        return None, "place_differs"
    if mpar and cand.parent and mpar != cand.parent:
        return None, "parent_differs"
    # one side qualified, the other bare: the bare one may be the other project of that name, so
    # only the strong signals (same document, shared attribute) may merge them
    one_sided = bool(mp) != bool(cp) or bool(mpar) != bool(cand.parent)
    if not one_sided:
        if mp and same_place(mp, cp):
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


async def _pick_duplicate(
    session: AsyncSession,
    m: MentionIn,
    qualified: list[_Candidate],
    by_id: dict[str, Entity],
    places: frozenset[str],
) -> _Candidate | None:
    """When the tied best candidates are all exact-name nodes of one name, at the same place and
    parent, they are duplicates of one thing that an earlier decision split: join the one with
    the most mentions rather than add yet another duplicate. Never for people, and never when the
    tied nodes are in different places (that tie is real: "Skyline Heights" in two cities)."""
    top = qualified[0]
    key = (_TIER[top.rule], _SIGNAL[top.signal])
    tied = [c for c in qualified if (_TIER[c.rule], _SIGNAL[c.signal]) == key]
    if m.type in _NO_UNIQUE_NAME or any(c.rule not in ("exact", "alias") for c in tied):
        return None
    ents = [by_id[c.id] for c in tied]
    eff = [e.place or _place_in(e.norm_name, places) for e in ents]
    if len({e.norm_name for e in ents}) != 1 or len({e.parent for e in ents}) != 1:
        return None
    if any(not (a == b or same_place(a, b)) for a in eff for b in eff):
        return None
    counts = dict(
        (
            await session.execute(
                select(Mention.entity_id, func.count())
                .where(Mention.entity_id.in_([c.id for c in tied]))
                .group_by(Mention.entity_id)
            )
        ).all()
    )
    best = min(tied, key=lambda c: (-counts.get(c.id, 0), c.id))
    best.signal = f"{best.signal}+duplicate"
    return best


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
    places = await known_places(session, account_id)
    if m.place:
        places = places | {m.place}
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
            names = [(e.norm_name, e.name), *((a, None) for a in (e.aliases or []))]
            best = max(
                (
                    _fuzzy(norm, n)
                    for n, raw in names
                    if not distinguishing(
                        norm,
                        n,
                        places,
                        raw_a=m.name,
                        raw_b=raw,
                        parent_a=m.parent,
                        parent_b=e.parent,
                    )
                ),
                default=0.0,
            )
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
            if cos < EMBED_MIN or eid in matched:
                continue
            e = by_id.get(eid)
            if e is None or distinguishing(
                norm,
                e.norm_name,
                places,
                raw_a=m.name,
                raw_b=e.name,
                parent_a=m.parent,
                parent_b=e.parent,
            ):
                continue  # similar vectors never merge names that differ where it matters
            matched[eid] = _Candidate(eid, "embedding", cos)

    qualified: list[_Candidate] = []
    reasons: list[str] = []
    same_name = [e for e in rows if norm and (norm == e.norm_name or norm in (e.aliases or []))]
    unique_ok = (
        len(same_name) == 1
        and m.type not in _NO_UNIQUE_NAME
        and m.parent is None
        and len(norm.split()) >= 2
    )
    for c in matched.values():
        signal, reason = await _context(session, by_id[c.id], m, places)
        if (
            signal is None
            and reason == "no_context"
            and unique_ok
            and c.rule in ("exact", "alias")
            and by_id[c.id].parent is None
        ):
            # the only entity of this type with exactly this name, no qualifier on either side
            signal = "unique_name"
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
        if tied:
            pick = await _pick_duplicate(session, m, qualified, by_id, places)
            if pick is not None:
                top, tied = pick, False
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
