# Knowledge engine baseline

## Text baseline, corpus 1 (2026-12-01)

Command: `uv run zk eval --corpus corpus1 --mode text` (from `services/knowledge`).

- 20 documents, 108 questions.
- Embeddings: nomic-embed-text-v1.5. Reranker: bge-reranker-base, depth 20, top 12, context budget 3000 tokens.
- Answer model: `anthropic/claude-haiku-5-5` through Zerolag's gateway. LLM grader (multihop only, when the string match fails): the same model. It was used on 9 questions and accepts only an exact YES.
- Relevance floor: -3.0 (see below).

| Type | n | Accuracy | Citation precision | Refusal correct | hit@5 | hit@ctx | Wrong-doc rate | Uncited | Errors |
|---|---|---|---|---|---|---|---|---|---|
| lookup | 25 | 96.0% | 94.0% | 100% | 100% | 100% | 0% | 0 | 0 |
| table | 18 | 88.9% | 57.4% | 100% | 61.1% | 94.4% | 0% | 0 | 0 |
| multihop | 22 | 59.1% | 87.2% | 59.1% | 54.5% | 59.1% | 0% | 0 | 0 |
| superseded | 21 | 33.3% | 59.1% | 100% | 38.1% | 42.9% | 4.8% | 1 | 0 |
| contradiction | 6 | 100% | 94.4% | 100% | 66.7% | 100% | 0% | 0 | 0 |
| unanswerable | 16 | 100% | - | 100% | - | - | - | 0 | 0 |
| **all** | 108 | **75.9%** | **76.2%** | **91.7%** | 65.2% | 76.1% | **1.2%** | 1 | 0 |

Second run, after the metric fixes: an answered question with no valid citation now scores 0.0 citation precision and counts as wrong-document; errors count as incorrect. The only change in raw behaviour is the stricter superseded check (an answer that gives the earlier price as current no longer passes), which moved superseded accuracy from 42.9% to 33.3%.

- Total cost: $0.0287 (108 answers plus 9 grader calls).
- Retrieval latency (hybrid search plus rerank, CPU, per question): p50 476 ms, p95 906 ms. Answer-model time is not included.

### Definitions

- Accuracy: any accept string present (all of them for contradiction); numbers normalised (commas, rupee sign, INR, "lakhs"); unanswerable is correct only for the exact refusal sentence.
- Citation precision: share of cited passages whose (document, unit) is in the answer key's sources. Averaged over answerable questions that were answered (not refused); an answer with no valid citation scores 0.
- Refusal correct: refused exactly when the question is unanswerable. An answerable question that gets the refusal counts against it (over-refusal).
- hit@5 / hit@ctx: every source unit of the answer key is among the first 5 / among all passages sent to the model.
- Wrong-doc rate: share of answered questions (with sources) whose citations point only at documents outside the sources; an uncited answer counts as wrong.

### What the numbers say

- Lookup and contradiction are solid. Unanswerable is 16/16.
- Superseded (33.3%) is a retrieval failure, not an answering failure: in 12 of 21 questions `price_revision_notice_prn_2026_07.pdf` page 1 never reaches the model, so the model answers from the old price list and cites it with confidence. These are silent wrong answers (not refusals), so the supersession rule in the prompt never gets the chance to apply. Highest-value fix for the next step.
- Multihop (59.1%) fails at the second hop: all 9 failures are refusals where the second document (e.g. the company profile "Group companies" section) was not retrieved. The correct refusal behaviour, but low recall.
- Table accuracy is good (88.9%) but citation precision is low (62%): the model often cites extra passages (brochure plus price list).
- Superseded accuracy also fails an answer that states the earlier price without a replacement word (earlier, previous, replaced, ...) within 40 characters of it ("was" only when adjacent). Re-scored from the saved run with no new model calls: no row changed, so the numbers above stand. LLM-error rows count only in the errors column and in accuracy, not in citation, refusal or wrong-doc means (none occurred in this run).

### Relevance floor: -3.0

The cross-encoder score (bge-reranker-base logits) of the best passage, on corpus 1:

- answerable questions: lowest best-score -2.81 (a multihop), then -2.68, -2.35, -2.18, and everything else above -0.6;
- unanswerable questions: from -3.89 to +1.26, 4 of 16 below -3.0 (-3.89, -3.72, -3.47, -3.35), the rest overlapping the answerable range.

A floor of -3.0 sits below every answerable question's best score, so it never blocks an answerable question here, and saves the model call for 4 of 16 unanswerable ones. A higher floor would refuse more unanswerable questions without a call but would start dropping answerable multihop ones. The margin to the lowest answerable score is only 0.19, so this floor may need revisiting on corpus 2. The model still handles the other 12 unanswerable questions correctly.

**Caveat: the floor was fitted on corpus 1, the same set it is scored on.** The refusal numbers (91.7% overall, 100% on unanswerable) are therefore optimistic until the floor is validated on corpus 2 or a held-out set. In this run the floor itself only skipped the model call for 4 of 16 unanswerable questions; the model did the rest.

## Graph against text, corpus 1 (2026-12-01, Task 9)

**Verdict: the graph does not clear the bar. It must not be the default.** The bar (§7a) is
multihop accuracy +10 points or more, with lookup accuracy down by 2 points at most. Multihop moved
from 59.1% to 59.1% (+0.0) as specified, and to 63.6% (+4.5, one question net) after a post-hoc
change. Lookup held at 96.0% in both runs. Superseded, table and contradiction questions did gain;
the per-type deltas are below.

### Setup (the same for both modes)

- Database: a dedicated `zerolag_knowledge_eval` database, not the dev data. Command:
  `ZEROLAG_KNOWLEDGE_DATABASE_URL=…/zerolag_knowledge_eval uv run zk eval --corpus corpus1 --mode text|graph`.
- Same 20 documents and the same chunks: the graph ingest ran first, and text mode reused it.
- Same 108 questions, the same answer model and grader (`anthropic/claude-haiku-5-5`), the same
  floor (-3.0), reranker and context budget (3000 tokens).
- Graph ingest: `graph=True` with the corpus-1 ontology (`evals/corpus1/ontology.yaml`).
  - Extraction: `anthropic/claude-haiku-5-5`, escalating to `anthropic/claude-sonnet-5-5`.
  - 131 model calls: 130 Haiku and 1 Sonnet, so **1 chunk escalated**.
  - **0 failed chunks**.
  - **Extraction cost $0.0756**, 206 s for 20 documents.
- Graph mode: `route` picks the route by rules only.
  - Lookup questions run exactly the text pipeline.
  - Multihop questions get PPR over the scope's visible subgraph, adapted from HippoRAG 2:
    damping 0.5, passage-node weight 0.05, link top 10, top 8 facts, top 12 PPR chunks.
  - Graph chunks alternate with the reranked chunks, after the best reranked one.
  - Facts are rendered as passages ("Subject —relation→ Object (effective date)") that cite
    their in-scope sources. They share the budget, at most 25% of it.
  - Time-sensitive wording ("current", "currently", "revised", "latest", "now", "after the
    revision") also routes to graph facts, which carry effective dates.
  - **Caveat: these route rules and the time-word list were written after seeing the corpus-1
    question list.** The superseded gain below is therefore measured on the questions that
    shaped the rule. It must be confirmed on corpus 2 (or another held-out set) before anyone
    relies on it.

### Results

Run A is graph mode exactly as specified. Run B adds a change made **after seeing run A** (see
"Post-hoc change"), so run B is not clean evidence for the bar. Text is one run of the unchanged
pipeline on the same database.

Accuracy, with **strict** citation precision in brackets. Strict means a cited graph-fact
passage counts only as its first in-scope source; see the caveat below the next table.

- Run A's strict figures were recomputed after the run, with no model calls: retrieval was re-run
  on the same database, all 108 contexts matched the saved run exactly, and the saved citations
  were rescored.
- Text mode has no fact passages, so its strict and generous figures are the same.
- Run B's strict figures could not be recomputed: the eval database was rebuilt for the
  resolution fix before the rescore. Run B's brackets show the **generous** figure (marked g).

| Type | n | Text | Graph run A | Δ A | Graph run B | Δ B |
|---|---|---|---|---|---|---|
| lookup | 25 | 96.0 (92.0) | 96.0 (94.7) | **+0.0** | 96.0 (96.0 g) | **+0.0** |
| multihop | 22 | 59.1 (87.2) | 59.1 (83.3) | **+0.0** | 63.6 (82.1 g) | **+4.5** |
| superseded | 21 | 33.3 (63.1) | 66.7 (76.8) | +33.3 | 81.0 (83.3 g) | +47.6 |
| table | 18 | 88.9 (58.5) | 100.0 (63.1) | +11.1 | 94.4 (56.1 g) | +5.6 |
| contradiction | 6 | 83.3 (83.3) | 100.0 (94.4) | +16.7 | 100.0 (100.0 g) | +16.7 |
| unanswerable | 16 | 100.0 (-) | 100.0 (-) | +0.0 | 100.0 (-) | +0.0 |
| **all** | 108 | **75.0 (76.0)** | **84.3 (81.5)** | +9.3 | **87.0 (82.2 g)** | +12.0 |

Other overall figures:

| Run | Refusal correct | Wrong-doc rate | hit@ctx strict | hit@ctx generous | Cite strict | Cite generous | Answer and grader cost | Retrieval p50 / p95 |
|---|---|---|---|---|---|---|---|---|
| Text | 91.7 | 1.2 | 76.1 | 76.1 | 76.0 | 76.0 | $0.0288 | 463 / 904 ms |
| Graph run A | 91.7 | 1.2 | 89.1 | 89.1 | 81.5 | 81.3 | $0.0363 | 473 / 898 ms |
| Graph run B | 92.6 | 1.2 | not recomputed | 90.2 | not recomputed | 82.2 | $0.0356 | 477 / 917 ms |

**Caveat: the generous variant.**
- The generous variant (`hit_at_ctx`, `citation_precision`, and the figures run during Task 9)
  counts a graph-fact passage as **every** one of its in-scope source units.
- So a fact can put a source unit "in context" although that unit's chunk text never reached the
  model; the model saw only the one-line fact.
- Citing a fact that has one right and one wrong source scores 0.5, not 0 or 1.
- The strict variant (`hit_at_ctx_strict`, `citation_precision_strict`) counts a fact as its
  **first** in-scope source only. It is the headline from now on.
- `zk eval` prints both: `cite%` and `hit@ctx%` are strict, `cite+%` and `ctx+%` are generous.
- In run A the two barely differ (overall citation precision 81.5 strict against 81.3 generous;
  hit@ctx 89.1 for both). They can diverge on a graph with more multi-source facts.

- Graph-mode latency covers hybrid search, rerank, linking and PPR, on CPU. For the 73 questions
  routed to the graph it was p50 473 ms and p95 891 ms in run A, and 477 ms and 917 ms in run B.
  The graph step adds about 10 ms once the scope's subgraph is cached. The first question pays
  the load.
- Routing over the 108 questions:
  - 20 of 22 multihop questions went to the graph (14 by relative clause, 6 by linked
    entities); 2 went to text.
  - 20 of 21 superseded questions went to the graph (13 by time words, 7 by linked entities).
  - 11 of 25 lookups, 14 of 18 table questions and 8 of 16 unanswerable questions also went to
    the graph (by aggregation words or linked entities). None of these lost accuracy.
- **Noise:** contradiction-006 flipped between runs although its context was identical (it was
  routed to lookup). The answer model is not deterministic, so ±1 question is noise: ±4.5 points
  on multihop (n=22).
- Total spend for this task: $0.0756 extraction + $0.0288 + $0.0363 + $0.0356 = **$0.176**
  (cap $0.60).

### Merge statistics (the account graph after ingest)

**Counts:** 342 entities (210 named, 132 value nodes), 676 mentions, 403 facts.

**Merge log by rule:**

| Rule | Count |
|---|---|
| exact | 240 |
| new | 142 |
| value | 132 |
| new_blocked | 49 |
| alias | 45 |
| fuzzy | 37 |
| new_ambiguous | 19 |
| embedding | 11 |
| parent_link | 1 |

**Near-name pairs kept separate:**
- Palm Grove Goa / Kochi: **yes**.
- Skyline Heights Pune / Mumbai: **no**. Two "Skyline Heights Pune" entities carry the alias
  "skyline heights mumbai". These are `embedding` merges (cosine 0.921, signal
  `same_document`) in `people_directory.xlsx` and `price_list_2026.xlsx`.

### Why multihop did not move: entity resolution, not ranking

The graph Task 8 built is both fragmented and over-merged on this corpus. PPR cannot walk a path
that is not there.

**Fragmented:**
- "Corvane Southern Estates Pvt Ltd" is 3 separate entities: the Kochi brochure plus press
  release, the Orchid Square brochure, and the company profile. A fourth, "Southern Estates Pvt
  Ltd", is also separate.
- "Orchid Square Bengaluru" is 5 entities. "Skyline Heights Mumbai" is 4.
- So the chain project → developed_by → company → directs ← director (multihop-010…014) breaks
  at the company. This is the recall gap parked in Task 8 ("same-name org across docs without
  shared context stays split").

**Over-merged:**
- `fuzzy` with signal `parent` merges sibling unit types: "Skyline Heights Pune · 1 BHK" absorbed
  2 BHK, 2.5 BHK, 3 BHK, 3 BHK Large, 3 BHK Premium and 4 BHK. Their `token_set_ratio` is
  about 96, from the long shared prefix.
- `embedding` (cosine 0.92 to 0.95) merges Compact and Penthouse the same way.
- As a result, a fact can read "Skyline Heights Pune · 3 BHK —has base price→ … 2 BHK · 86 lakh".
  These wrong facts went into the context of multihop-017 and multihop-018 (both refused).
- 37 of the 37 fuzzy merges and 9 of the 11 embedding merges used the `parent` signal.

**No Person→Project relation in the ontology:**
- The people-directory hop (multihop-001…009) can rely only on passage edges (a chunk that
  mentions both).
- Text retrieval already answers all 9 of them.
- multihop-006 regressed: alternating graph chunks with reranked ones pushed brochure page 1 out
  of the 12-passage cap.

**Where the graph did help:** superseded questions. The facts carry effective dates, and the
revision notice reached the model as cited facts. Before, it never made it into the top 12.

### Post-hoc change (made after seeing run A; run B)

1. **Synonymy edges** (`retrieve/subgraph.synonyms`). These join two visible entities of the same
   type that share a normalised in-scope surface name, unless their in-scope qualifiers name a
   different place or parent. HippoRAG 2 builds synonymy edges, using name-embedding kNN; run A
   had left them out.
   - Before: multihop 59.1, superseded 66.7, table 100.0, overall 84.3.
   - After: multihop 63.6, superseded 81.0, table 94.4, overall 87.0.
2. **Identical fact lines merged** into one passage that cites all their sources. A pure rendering
   fix: split entities had produced repeated lines.

No other parameter was changed. Damping, passage-node weight, link thresholds (keyword 0.6,
embedding 0.75 × 0.5), top facts and chunks, and the route rules are as first written. Run B's
code is the committed code.

### What would decide "graph only for some question types"

- Superseded questions gained +33 to +48 points with lookups unchanged. Routing only
  time-sensitive questions to graph facts looks worth keeping, but it is measured on the same
  questions that motivated the rule, so it needs a held-out check: corpus 2.
- Multihop needs entity resolution fixed before PPR can be judged fairly:
  - merge same-name named entities across documents when no qualifier conflicts;
  - never fuzzy- or embedding-merge siblings whose names differ in a number or a size word;
  - re-run this ablation after that fix.

## Clean run (frozen), corpus 1 (2026-12-01)

**Verdict: FAIL.**
- Multihop went from 59.1% to 54.5% (**−4.6 points**, one question); the bar is +10 or more.
- Lookup held at 96.0% (**+0.0**; the bar allows −2 at most).
- The graph is not the default.

**Settings (declared before running, not changed after):**
- Code at `e983a9c`. That is run B's retrieval (synonymy edges and merged fact lines) plus the
  fixed resolver.
- Answer model and grader: `anthropic/claude-haiku-5-5`.
- Floor -3.0, budget 3000 tokens, rerank depth 20.
- No re-ingest. Both modes ran on the rebuilt `zerolag_knowledge_eval` graph and its chunks.
- Commands: `zk eval --corpus corpus1 --mode text`, then `--mode graph`.
- Results files (git-ignored): `20261201T204947.json` (text) and `20261201T205146.json` (graph).

**Developed on corpus 1.** The resolution rules (`e983a9c`) and the routing words and rules were
both developed while looking at corpus 1. This run is therefore not a held-out test of either; it
is the best case for the graph on this corpus. Corpus 2 has to confirm anything positive here.

The table shows text → graph for each column. Accuracy is the bar's metric. Citation precision
and hit@ctx are the strict versions (a fact counts as its first source only):

| Type | n | Accuracy | Δ | Citation precision (strict) | Refusal correct | Wrong-doc | hit@ctx (strict) |
|---|---|---|---|---|---|---|---|
| lookup | 25 | 96.0 → 96.0 | **+0.0** | 94.0 → 93.3 | 100 → 100 | 0 → 0 | 100 → 100 |
| multihop | 22 | 59.1 → 54.5 | **−4.6** | 87.2 → 87.5 | 59.1 → 54.5 | 0 → 0 | 59.1 → 59.1 |
| superseded | 21 | 28.6 → 38.1 | +9.5 | 59.5 → 69.8 | 100 → 100 | 0 → 0 | 42.9 → 57.1 |
| table | 18 | 94.4 → 100.0 | +5.6 | 59.3 → 66.8 | 100 → 100 | 0 → 5.6 | 94.4 → 100 |
| contradiction | 6 | 83.3 → 100.0 | +16.7 | 100 → 94.4 | 100 → 100 | 0 → 0 | 100 → 100 |
| unanswerable | 16 | 100 → 100 | 0 | - | 100 → 100 | - | - |
| **all** | 108 | **75.0 → 77.8** | +2.8 | **77.1 → 80.7** | 91.7 → 90.7 | 0 → 1.2 | 76.1 → 80.4 |

The generous versions for graph mode, overall: citation precision 80.1, hit@ctx 83.7.

**Questions that changed (graph against text):**
- Lost: multihop-006 (refused).
- Gained: superseded-003, superseded-013, table-015 and contradiction-006.
- contradiction-006 was routed to lookup, so its context was identical in both modes. Its flip is
  answer-model noise of ±1 question, which is ±4.5 points on multihop.

**Resolution metrics printed by the graph run** (`evals/resolution.py`, against `world.yaml`):
- Merge precision 1.0: 0 wrong merges among 86 matched entities.
- Split rate 0.0: all 86 true things were found, none split.
- Near-name pairs separate: Skyline Heights Pune/Mumbai yes, Palm Grove Goa/Kochi yes.
- Graph: 342 entities (208 named), 681 mentions, 456 facts.
- Merge log: exact 336, new 190, value 134, new_blocked 18, parent_link 2, embedding 1.
- 1 failed extraction chunk in the rebuild. Extraction cost recorded on the documents: $0.0366.
  It was not spent in this run: the rebuild was done earlier, from the cache.

**Latency** (retrieval, CPU):
- Text: p50 464 ms, p95 899 ms.
- Graph: p50 470 ms, p95 897 ms over all questions; p50 470 ms, p95 896 ms for the 46 questions
  routed to the graph.

**Cost of this run:** $0.0288 (text) + $0.0330 (graph) = **$0.0618** (cap $0.10).

**What the clean run shows** (observations only; nothing was changed):
- **With resolution fixed, ranking is now the limit.** Facts are scored by the PPR mass of their
  two ends. That favours every fact next to the seed project (`has_unit_type`, `has_amenity`,
  `located_in`), so the second-hop facts never make the top 8. Examples:
  - multihop-012 (the Kochi developer's director) was shown only Palm Grove Kochi's amenities and
    unit types.
  - superseded-001 was shown only unit-type links, not the dated price facts.
- **Routing changed with the graph.**
  - 46 questions were routed to the graph, against 73 in run B.
  - 8 of 22 multihop questions (the booking-amount and brokerage ones) no longer link two separate
    entities, so they ran the text pipeline.
  - 8 of 21 superseded questions have no time word ("What price should I quote today…") and ran
    the text pipeline.
- **The earlier superseded gains (+33 to +48) do not hold.** They partly depended on the
  over-merged graph, which put many price facts next to each project. The clean gain is +9.5.
- **Not tried, so not claimed:** HippoRAG's own fact selection (question-to-fact embedding
  similarity before PPR) and a different fact score. Either would be a new experiment with
  settings declared in advance, ideally judged on corpus 2.

## Graph round 2: HippoRAG 2 retrieval, judged on held-out data

### Frozen configuration (committed before any held-out run)

**Code:** this commit (`feat(knowledge): HippoRAG 2 query-to-fact retrieval`). Nothing below
changes for the corpus 2 and corpus 3 runs.

**Routing** (rules only):
- A question is `lookup` (the text pipeline, unchanged) only when it links exactly one entity
  group and has no aggregation or relative-clause wording.
- Every other question goes to the graph, including questions that link no entity.
- The round-1 time words were removed.
- Linking thresholds are unchanged: keyword 0.6, embedding 0.75 × 0.5, top 10.

**Graph retrieval** (`retrieve/graph.py::hipporag_rank`):
1. Facts: every fact source is embedded at ingest as "subject relation object", using that
   chunk's own mention names (`fact_embeddings`, nomic-embed).
   - The question is scored in SQL against in-scope rows only.
   - Each fact keeps its best in-scope source.
   - Scores are min-max normalised over the scope's facts.
2. The top 20 facts by cosine are re-ordered by the local cross-encoder (bge-reranker-base), and
   the top 5 are kept (HippoRAG 2 `linking_top_k`). This stands in for HippoRAG 2's LLM filter;
   no model call happens before answering.
3. Entity seeds: for each kept fact's two entities, the fact score divided by the number of
   in-scope passages mentioning the entity, averaged; the top 5 entities are kept.
4. Passage seeds: the dense top 200 in-scope passages, min-max cosine × 0.05.
5. PPR (SciPy): damping 0.5, 30 iterations, over the visible subgraph. Synonymy edges as in run B.
   Every seeded passage is a node.
6. Context:
   - the top 12 passages by PPR mass, within the 3000-token budget;
   - the kept facts, plus siblings (same subject and relation, a different effective date), as
     fact passages: at most 25% of the budget and 10 facts, citing their best-matching source
     first;
   - with no in-scope fact, the question falls back to the text pipeline.
7. The relevance floor (-3.0) is still applied to the text cross-encoder's best score.

**Answering:** `anthropic/claude-haiku-5-5` answers and grades. Floor -3.0, budget 3000, rerank
depth 20.

**Held-out inputs:**
- Corpus 2: the ontology was drafted by `zerolag_ontology.draft` (`anthropic/claude-sonnet-5-5`,
  $0.0368) from the first 3 pages of each of the 3 filings (6000 characters each). It is used
  with no hand edits: `evals/corpus2/ontology.yaml`, 21 entity types and 18 relations, mostly
  cover-page types.
- Corpus 3: the base ontology (`evals/corpus3/ontology.yaml`).
- Extraction: Haiku, escalating to Sonnet. Each corpus is in its own database
  (`zerolag_knowledge_eval2` and `zerolag_knowledge_eval3`, account `eval`).
- Extractions are cached in `evals/results/extractions-corpus{2,3}.jsonl` (git-ignored).

### Corpus-1 development (the only tuning set)

There was one run, on a copy of the rebuilt corpus-1 graph (`zerolag_knowledge_eval1r2`, with
fact vectors backfilled). No parameter was changed after it; the configuration above is
iteration 1.

Accuracy, with strict citation precision in brackets:

| Type | n | Text (frozen run, `20261201T204947`) | Graph round 2 (`20261201T210952`) | Δ |
|---|---|---|---|---|
| lookup | 25 | 96.0 (94.0) | 96.0 (92.0) | +0.0 |
| multihop | 22 | 59.1 (87.2) | 81.8 (86.2) | **+22.7** |
| superseded | 21 | 28.6 (59.5) | 33.3 (58.7) | +4.7 |
| table | 18 | 94.4 (59.3) | 100.0 (67.0) | +5.6 |
| contradiction | 6 | 83.3 (100) | 100.0 (94.4) | +16.7 |
| unanswerable | 16 | 100 | 100 | 0 |
| all | 108 | 75.0 (77.1) | 82.4 (77.9) | +7.4 |

- Refusal correct: 96.3.
- Wrong-doc rate: 1.1 overall, 4.0 on lookups.
- Retrieval latency: p50 645 ms, p95 1198 ms overall; for the 36 questions routed to the graph,
  p50 716 ms and p95 1237 ms.
- Answer cost $0.0308.
- On corpus 1 this clears the bar, but corpus 1 is where the design was developed. The verdict
  comes only from corpus 2 and corpus 3, below.

### Held-out results (frozen configuration, run once each)

**Verdict: FAIL on both held-out corpora.** On neither corpus does the graph improve multihop
accuracy at all; the bar asks for +10. Text stays the default.

The graph's +22.7 multihop points on corpus 1 do not carry over. Corpus 1 is where the design was
developed, so it does not count.

#### Corpus 2 (SEC 10-Ks: Crocs, Duolingo, Wingstop; 41 questions)

**Only one of the three filings has a graph.**
- The extraction cap ($1.50 for both corpora) ran out partway through corpus 2.
- The drafted ontology fits these filings badly: 140 of 552 calls escalated to Sonnet.
- Crocs: 426 chunks, 389 facts, 3 failed chunks.
- Duolingo: 373 failed chunks, no facts.
- Wingstop: 288 failed chunks, no facts.
- A question about Duolingo or Wingstop can therefore use only text and Crocs facts.

So this run tests the frozen configuration on a partial graph, not on a complete one.

Accuracy, with strict citation precision in brackets (text → graph):

| Type | n | Accuracy | Δ | Refusal correct | Wrong-doc | hit@ctx (strict) |
|---|---|---|---|---|---|---|
| lookup | 16 | 81.2 (65.6) → 81.2 (65.4) | **+0.0** | 81.2 → 81.2 | 0 → 0 | 81.2 → 81.2 |
| multihop | 8 | 50.0 (43.8) → 50.0 (56.2) | **+0.0** | 50.0 → 50.0 | 0 → 0 | 12.5 → 0.0 |
| table | 10 | 90.0 (51.8) → 90.0 (52.8) | +0.0 | 90.0 → 90.0 | 0 → 0 | 100 → 100 |
| unanswerable | 7 | 100 → 100 | 0 | 100 → 100 | - | - |
| all | 41 | 80.5 (57.5) → 80.5 (59.6) | +0.0 | 80.5 → 80.5 | 0 → 0 | 70.6 → 67.7 |

- No question changed its result.
- On the 12 questions sourced from Crocs (4 lookup, 4 multihop, 4 table), the only filing with a
  graph, text and graph scored the same: 3, 2 and 3 correct.
- Routing:
  - 18 of 41 questions went to the graph, almost all by the aggregation words ("total",
    "higher", "more").
  - 4 of 8 multihop questions stayed on text.
- Latency:
  - text: p50 1232 ms, p95 2334 ms;
  - graph: p50 1454 ms, p95 2594 ms overall, and p50 2282 ms, p95 2664 ms for the 18 questions
    routed to it.
- Results: `20261201T212613.json` (text) and `20261201T212745.json` (graph).

#### Corpus 3 (HotpotQA distractor slice: 50 multihop questions, 200 paragraphs)

Graph: 1149 entities (1110 named), 1255 mentions, 571 facts, 0 failed chunks. 37 of 237 calls
escalated to Sonnet. Extraction cost $0.304.

There is no ground truth for entity resolution here (no world.yaml). The merge log reads: new
1077, exact 93, value 39, new_blocked 33, embedding 12, fuzzy 1. Almost every mention is its own
entity, which suits short single-topic paragraphs.

| Type | n | Accuracy (text → graph) | Δ | Citation precision (strict) | Refusal correct | Wrong-doc | hit@ctx (strict) |
|---|---|---|---|---|---|---|---|
| multihop | 50 | 90.0 → 90.0 | **+0.0** | 96.6 → 97.6 | 98.0 → 96.0 | 0 → 0 | 98.0 → 98.0 |

- The graph gained 2 questions (multihop-018 and 042) and lost 2 (004 and 046).
- Text retrieval already puts both gold paragraphs in context for 98% of questions, so the
  graph could add at most +10 here. There are no lookup questions in this slice.
- 33 of 50 questions were routed to the graph.
- Latency:
  - text: p50 1292 ms, p95 2476 ms;
  - graph: p50 1310 ms, p95 2138 ms overall, and p50 1405 ms, p95 2085 ms for the routed
    questions.
- Results: `20261201T212226.json` (text) and `20261201T212415.json` (graph).

#### Verdict against the bar (multihop +10 or more, lookup down 2 points at most)

| Corpus | Multihop Δ | Lookup Δ | Verdict |
|---|---|---|---|
| 1 (development, not counted) | +22.7 | +0.0 | would pass, but tuned here |
| 2 (held out, graph for 1 of 3 filings) | +0.0 | +0.0 | **fail** |
| 3 (held out, HotpotQA) | +0.0 | n/a | **fail** (text near the ceiling) |

#### Spend for round 2

| Item | Cost |
|---|---|
| Ontology draft | $0.0368 |
| Corpus-1 development run | $0.0308 |
| Extraction, corpus 2 | $1.0816 |
| Extraction, corpus 3 | $0.3044 |
| Corpus 3 evals | $0.0198 + $0.0210 |
| Corpus 2 evals | $0.0227 + $0.0228 |
| **Total** | **$1.540** (cap $2.00; extraction $1.386 against its $1.50 cap) |

#### Caveats

- **Corpus 2 is incomplete.** Only Crocs has a graph, so the result there says little about the
  two companies with no graph. A full corpus-2 graph with this drafted ontology would cost about
  $3 at the observed rate. A better-fitting ontology would cut the escalations.
- **Small samples.** Corpus 2 has n=8 multihop, and ±1 question is ±12.5 points. Corpus 3 has
  n=50 with text at 90%.
- **The corpus-1 gain is in-sample.** The design was developed on corpus 1. The round-2 changes
  themselves (fact retrieval, routing) were not tuned there beyond one run, but this
  configuration was still chosen with corpus 1 in view.
