"""Link a question to visible entities: surface names, keywords and name embeddings. No LLM.

- keyword: the share of an entity's in-scope name words (stop words dropped) that the question
  contains; all of them (an exact or alias match) scores 1.0; at least KEYWORD_MIN and one
  non-number word match is needed;
- embedding: cosine between the question and the entity's name embedding, for the
  EMBED_CANDIDATES nearest visible entities, kept from EMBED_MIN, scaled by EMBED_SCALE so an
  embedding-only link never outweighs a full name match.

Only entities with an in-scope mention can be linked, and keywords are matched against in-scope
surface names only. The stored entity embedding, however, is of the entity's canonical name,
which may have been first seen in another (possibly out-of-scope) document. It is used for
ranking only: no text from it reaches a prompt, a passage or an answer.
"""

import asyncio
import re
import unicodedata

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag_knowledge.ingest.embed import Embedder
from zerolag_knowledge.retrieve.subgraph import ScopeGraph, load_scope_graph
from zerolag_knowledge.scope import Scope

KEYWORD_MIN = 0.6
EMBED_MIN = 0.75
EMBED_SCALE = 0.5
EMBED_CANDIDATES = 5
LINK_TOP_K = 10

_STOP_WORDS = """a an the of in on at to for from by with and or is are was were be been what which who
    whom whose when where why how does do did can could should would will i me my we our you
    your it its this that these those there their any all about as into than then has have
    had not no yes if so per"""
STOP = frozenset(_STOP_WORDS.split())

_EMBED_SQL = text(
    """
    SELECT id, 1 - (embedding <=> CAST(:qvec AS vector)) AS cos
    FROM knowledge.entities
    WHERE account_id = :account AND id = ANY(:ids) AND embedding IS NOT NULL
    ORDER BY embedding <=> CAST(:qvec AS vector)
    LIMIT :k
    """
)


def words(s: str) -> list[str]:
    s = unicodedata.normalize("NFKC", s or "").casefold().replace("’", "'")
    return [w for w in re.findall(r"[a-z0-9]+(?:\.[0-9]+)?", s) if w not in STOP]


def keyword_score(name: str, question_words: set[str]) -> float:
    toks = set(words(name))
    if not toks:
        return 0.0
    hit = toks & question_words
    if not any(not w.replace(".", "").isdigit() for w in hit):
        return 0.0
    share = len(hit) / len(toks)
    return share if share >= KEYWORD_MIN else 0.0


def keyword_links(graph: ScopeGraph, question: str) -> dict[str, float]:
    qw = set(words(question))
    out: dict[str, float] = {}
    for eid, names in graph.surface.items():
        best = max(keyword_score(n, qw) for n in names)
        if best > 0:
            out[eid] = best
    return out


async def link(
    session: AsyncSession,
    account_id: str,
    scope: Scope,
    question: str,
    *,
    embedder: Embedder,
    graph: ScopeGraph | None = None,
    top_k: int = LINK_TOP_K,
) -> list[tuple[str, float]]:
    """[(entity id, weight)] best first, at most `top_k`."""
    graph = graph or await load_scope_graph(session, account_id, scope)
    if not graph.surface:
        return []
    scores = keyword_links(graph, question)
    qvec = await asyncio.to_thread(embedder.embed_query, question)
    rows = await session.execute(
        _EMBED_SQL,
        {
            "qvec": "[" + ",".join(f"{x:.7g}" for x in qvec) + "]",
            "account": account_id,
            "ids": sorted(graph.surface),
            "k": EMBED_CANDIDATES,
        },
    )
    for eid, cos in rows:
        if cos is not None and cos >= EMBED_MIN:
            scores[eid] = max(scores.get(eid, 0.0), float(cos) * EMBED_SCALE)
    # ties: the more specific (longer) name first
    ranked = sorted(
        scores.items(), key=lambda kv: (-kv[1], -len(words(graph.names.get(kv[0], ""))), kv[0])
    )
    return ranked[:top_k]
