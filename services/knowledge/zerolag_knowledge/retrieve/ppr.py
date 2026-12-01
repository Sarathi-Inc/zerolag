"""Personalised PageRank over the visible account graph (design §6.4).

Adapted from HippoRAG 2's retrieval step (MIT licence, Copyright (c) 2025 OSU Natural Language
Processing): `graph_search_with_fact_entities` and `run_ppr` in
https://github.com/OSU-NLP-Group/HippoRAG/blob/d5c8329422e0a0b834a15874545cb6a74b4f9b26/src/hipporag/HippoRAG.py
(commit d5c8329, 2026-10-06). What is kept:
- one undirected graph of entity nodes and passage (chunk) nodes; an entity-entity edge per fact,
  weighted by its number of source chunks; an entity-passage edge (weight 1) per mention;
- entity seeds weighted by their linking score divided by the number of passages that mention
  the entity (rare entities weigh more);
- passage seeds: the min-max normalised dense/hybrid score times `passage_node_weight` (0.05);
- synonymy edges between entity nodes (HippoRAG uses name-embedding kNN; here: the same type
  and the same normalised in-scope name, see `subgraph.synonyms`);
- damping 0.5; passages ranked by their PageRank score.
What changed: igraph's prpack solver is replaced by SciPy sparse power iteration; question-to-fact
linking by an embedding model and LLM filter is replaced by `link` (aliases, keywords and entity
embeddings, no LLM); only the scope's visible subgraph is ever built.
"""

from collections.abc import Iterable, Mapping

import numpy as np
from scipy import sparse

PASSAGE_NODE_WEIGHT = 0.05  # HippoRAG 2 default
DAMPING = 0.5  # HippoRAG 2 default

Adjacency = dict[str, dict[str, float]]


def entity_node(entity_id: str) -> str:
    return "e:" + entity_id


def chunk_node(chunk_id: str) -> str:
    return "c:" + chunk_id


def _add_edge(adj: Adjacency, a: str, b: str, w: float) -> None:
    if a == b or w <= 0:
        return
    adj.setdefault(a, {})
    adj.setdefault(b, {})
    adj[a][b] = adj[a].get(b, 0.0) + w
    adj[b][a] = adj[b].get(a, 0.0) + w


def build_adjacency(
    facts: Iterable[tuple[str, str, int]],
    mentions: Iterable[tuple[str, str]],
    synonyms: Iterable[tuple[str, str]] = (),
) -> Adjacency:
    """Undirected weighted graph.

    `facts`: (source entity id, target entity id, number of in-scope source chunks); the caller
    passes only visible facts. `mentions`: (entity id, chunk id) for in-scope mentions.
    `synonyms`: (entity id, entity id) pairs judged the same thing at query time (weight 1).
    """
    adj: Adjacency = {}
    for s, t, n in facts:
        _add_edge(adj, entity_node(s), entity_node(t), float(max(n, 1)))
    seen: set[tuple[str, str]] = set()
    for e, c in mentions:
        if (e, c) not in seen:  # one passage edge per (entity, chunk), as in HippoRAG
            seen.add((e, c))
            _add_edge(adj, entity_node(e), chunk_node(c), 1.0)
    for a, b in set(synonyms):
        _add_edge(adj, entity_node(a), entity_node(b), 1.0)
    return adj


def seed_weights(
    entity_links: Iterable[tuple[str, float]],
    entity_chunk_counts: Mapping[str, int],
    passage_scores: Mapping[str, float],
    passage_node_weight: float = PASSAGE_NODE_WEIGHT,
) -> dict[str, float]:
    """HippoRAG 2's reset vector: linked entities (score / passages mentioning them) plus every
    candidate passage at min-max(score) * passage_node_weight. Keys are graph node ids."""
    seeds: dict[str, float] = {}
    for eid, w in entity_links:
        n = entity_chunk_counts.get(eid, 0)
        seeds[entity_node(eid)] = seeds.get(entity_node(eid), 0.0) + (w / n if n > 0 else w)
    if passage_scores:
        lo, hi = min(passage_scores.values()), max(passage_scores.values())
        span = hi - lo
        for cid, s in passage_scores.items():
            norm = (s - lo) / span if span > 0 else 1.0
            node = chunk_node(cid)
            seeds[node] = seeds.get(node, 0.0) + norm * passage_node_weight
    return seeds


def ppr(
    adjacency: Adjacency,
    seeds: Mapping[str, float],
    alpha: float = DAMPING,
    iters: int = 30,
    tol: float = 1e-10,
) -> dict[str, float]:
    """Personalised PageRank by power iteration: p = (1 - alpha) r + alpha W p.

    `alpha` is the probability of following an edge (HippoRAG's `damping`). W is the
    column-normalised weighted adjacency; a node with no edges sends its mass back to the reset
    vector. Only nodes in `adjacency` exist: seeds outside it are ignored, so nothing outside the
    visible subgraph is ever scored. Returns {node id: score} summing to 1 (empty without seeds).
    """
    nodes = sorted(set(adjacency) | {n for n in seeds if n in adjacency})
    if not nodes:
        return {}
    index = {n: i for i, n in enumerate(nodes)}
    r = np.zeros(len(nodes))
    for n, w in seeds.items():
        if n in index and w > 0 and np.isfinite(w):
            r[index[n]] += w
    if r.sum() <= 0:
        return {}
    r /= r.sum()

    rows, cols, vals = [], [], []
    for a, nbrs in adjacency.items():
        for b, w in nbrs.items():
            rows.append(index[b])
            cols.append(index[a])
            vals.append(w)
    w_mat = sparse.csr_matrix((vals, (rows, cols)), shape=(len(nodes), len(nodes)))
    out_deg = np.asarray(w_mat.sum(axis=0)).ravel()
    dangling = out_deg == 0
    inv = np.divide(1.0, out_deg, out=np.zeros_like(out_deg), where=~dangling)
    transition = w_mat @ sparse.diags(inv)  # column-stochastic except dangling columns

    p = r.copy()
    for _ in range(iters):
        nxt = (1 - alpha) * r + alpha * (transition @ p + p[dangling].sum() * r)
        done = np.abs(nxt - p).sum() < tol
        p = nxt
        if done:
            break
    p /= p.sum()
    return {n: float(p[i]) for n, i in index.items()}
