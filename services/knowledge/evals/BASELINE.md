# Knowledge engine baseline

## Plan 2 summary

- The four bars pass on corpus 1 only, which is the development set the settings were tuned on.
  Per-type counts there are small: superseded n=7 (a gain of one question is 14 points),
  multihop n=22.
- Held-out corpus 2 (SEC 10-Ks, 41 q): accuracy 78.0, strict citation 73.1 (below the 90 bar).
- Held-out corpus 3 (HotpotQA, 50 q): accuracy 90.0, strict citation 99.3.
- Latency target unmet: corpus 1 p50 is about 480 ms. The latency work (Task 4) is deferred to
  plan 3.
- Two-pass retrieval was rejected (off by default). The per-knowledge-base probe floor blocks
  no eval question.

# Plan 3 Task 4 (2026-12-02): retrieval speed

**Where the time goes** (retrieval only, no model cost, corpus 1 on a machine under load average
about 10 from other jobs, so absolute times are inflated): query embedding p50 13 to 18 ms, vector
SQL 2 ms, keyword SQL 1 ms, cross-encoder rerank 700 to 1000 ms (over 98% of retrieval). Corpus 2
(longer chunks): rerank 2.3 s under the same load. Concurrency and the query cache therefore save
only about 20 ms; the lever is the rerank.

**Changes** (`perf(knowledge): concurrent queries, query cache, lighter rerank`): vector and keyword
queries run concurrently on two connections (same candidates as sequential, tested); a 1024-entry
LRU of query embeddings; embedder and reranker load once per process under a lock; rerank depth
20 to 16. fastembed lists no int8 build of `bge-reranker-base` (only of `bge-reranker-v2-m3`), so
the brief's fallback applies. A community int8 ONNX exists (`Xenova/bge-reranker-base`,
`onnx/model_quantized.onnx`, 279 MB) but its repository states no licence; not adopted.

**Speed**, paired runs on the same loaded machine, corpus 1, 108 questions: depth 20 rerank p50
963 ms, retrieval p50 976 ms; depth 16 rerank p50 699 ms, retrieval p50 741 ms (24% lower). Applied
to the quiet-machine figure of about 480 ms, that is about 365 ms. The loaded-machine eval runs read
corpus 1 p50 890 ms / p95 1779 ms, corpus 2 1738 / 1926 ms, corpus 3 1027 / 1630 ms; they cannot be
compared with the quiet-machine baselines.

**Accuracy** (`--compare` against the saved baselines, text mode, floors recalibrated):

| Corpus | Accuracy | Strict citation | Refusal | hit@ctx strict | Verdict | Cost |
|---|---|---|---|---|---|---|
| 1 | 78.7 to 90.7 | 85.1 to 93.2 | 91.7 to 92.6 | 76.1 to 90.2 | ok | $0.352 |
| 2 | 75.6 to 78.0 | 67.3 to 71.6 | 80.5 to 82.9 | 70.6 to 67.7 | WORSE (hit@ctx, -2.9) | $0.306 |
| 3 | 88.0 to 88.0 | 99.3 to 99.3 | 96.0 to 98.0 | 98.0 to 98.0 | ok | $0.210 |

- Corpus 1's saved baseline file predates later plan 2 work, so its gains are not from this change.
- Corpus 2's one failing metric is a single question (lookup-010: its source chunk fell out of the
  16 reranked candidates; 1 of 41 is 2.4 points, and retrieval is deterministic). Accuracy, citation
  and refusal rose. Depth 18 or 20 would likely restore it but was not tried: choosing depth by one
  held-out question breaks the held-out rule. Total spend $0.87.

# Plan 2 Task 1 (2026-12-01): held-out baselines and a per-knowledge-base floor

Settings frozen before the runs: text mode, `openai/gpt-6.2-sol`, Haiku grader, `two_pass` off. Each
knowledge base now calibrates its own floor (`retrieve/floor.py`): the 95th percentile of the best
rerank scores of 40 off-topic probes (`retrieve/probes.txt`, written without looking at any corpus).

**Held-out baselines** (floor -3.0, fresh run, held database `zerolag_knowledge_held`; saved as
`baseline-corpus2.json` and `baseline-corpus3.json`):

| Corpus | Accuracy | Strict citation | Refusal | Wrong-doc | Cost |
|---|---|---|---|---|---|
| 2 (SEC 10-Ks, 41 q) | 75.6 | 67.3 | 80.5 | 0.0 | $0.285 |
| 3 (HotpotQA, 50 q) | 88.0 | 99.3 | 96.0 | 0.0 | $0.198 |

(Plan 1's single runs read 78.0 / 68.0 / 80.5 and 84.0 / 99.3 / 98.0: model noise of a few questions.)

**Calibrated floors and effect** (headline metrics before to after, `--compare` verdicts):

| Corpus | Floor (was -3.0) | Questions the floor now blocks | Accuracy | Strict cit. | Refusal | Wrong-doc | Verdict |
|---|---|---|---|---|---|---|---|
| 1 | -5.514 | 0 of 108 | 76.8 to 76.8 | 85.1 to 85.1 | 91.7 to 91.7 | 0.0 to 0.0 | ok |
| 2 | -3.675 | 0 of 41 | 75.6 to 75.6 | 67.3 to 67.3 | 80.5 to 80.5 | 0.0 to 0.0 | ok |
| 3 | 0.308 | 0 of 50 | 88.0 to 88.0 | 99.3 to 99.3 | 96.0 to 96.0 | 0.0 to 0.0 | ok |

- **How these were measured:** `python -m zerolag_knowledge.evals.replay_floor <corpus> <baseline>`
  calibrates on the existing eval knowledge base (no re-ingest), keeps the saved answers of every
  question the new floor does not touch, and answers live only the questions whose behaviour
  changes. Retrieval does not depend on the floor, so this equals a full run up to model noise. Only
  corpus 1 had such questions (4, cost $0.01); on corpus 2 and 3 no question's best score sits
  between the old and new floor, so nothing changed.
- **The probe floor is not a refusal mechanism on real documents.** Off-topic probes score very low
  on every corpus (-5.5 to 0.3), far below the best score of any question on that corpus, including
  the unanswerable ones (corpus 2: 5.55 to 9.72; answerable 2.20 to 10.30). So the floor blocks
  nothing and never harms an answerable question. Refusal on corpus 2 (7 of 7 unanswerable) still
  rests on the answer model alone. Corpus 1 loses the old -3.0 floor's 4 early refusals (best scores
  -3.35 to -3.89); the model refused all 4 itself.
- Calibrating on corpus 2 changed nothing, as predicted: nothing was tuned on it.
- Total spend: $0.49.

# Final report (2026-12-01, Level 4 plan 1, Task 10)

## Summary

**Default configuration: text retrieval, answer model `openai/gpt-6.2-sol`, no contextual line,
relevance floor -3.0, extraction (only when the graph is on) `anthropic/claude-haiku-5-5`.** Set in
`KnowledgeSettings` (`zerolag_knowledge/config.py`); `tests/test_config_defaults.py` asserts them.

Pass or fail against the §7a bars, corpus 1, default configuration (108 questions, one run):

| Bar | Target | Result | Verdict |
|---|---|---|---|
| Accuracy | at least 85% | 76.8% | **FAIL** |
| Strict citation precision | at least 90% | 85.1% | **FAIL** |
| Refusal correctness | at least 90% | 91.7% | pass (fitted on this set, see risks) |
| Wrong-document rate | at most 5% | 0.0% | pass |

- The accuracy miss is a retrieval miss, not an answering miss: superseded (33.3%) and multihop
  (59.1%) fail because the needed passage never reaches the model (hit@ctx 42.9% and 59.1%). Every
  answer model tested scores within one question of the others (75.9 to 77.8%).
- **Graph verdict (unchanged): the graph does not clear the bar and is not the default.** The
  clean frozen run moved multihop +0.0 points (the bar is +10). Graph mode reached 84.3% (run A) and
  87.0% (run B, tuned after seeing run A) on corpus 1, but its routing words were written after
  seeing the corpus-1 questions. It is kept as an option, off by default.
- **Held-out, never used for tuning** (text mode, default configuration, one run each):
  - Corpus 2 (3 real SEC 10-Ks, 41 questions): accuracy 78.0%, strict citation 68.0%, refusal
    correctness 80.5%, wrong-document 0.0%, hit@ctx 70.6%. All 7 unanswerable questions were refused
    correctly.
  - Corpus 3 (HotpotQA slice, 200 documents, 50 multihop questions): accuracy 84.0%, strict citation
    99.3%, refusal correctness 98.0%, wrong-document 0.0%, hit@ctx 98.0%.
- **The relevance floor did not transfer.** On corpus 2 every question, answerable or not, has a best
  rerank score between 2.2 and 9.7 (unanswerable: 5.5 to 9.7), so a floor of -3.0 never fires. The
  7/7 unanswerable result on corpus 2 comes from the answer model refusing, not from the floor. The
  floor is dead weight on real documents; the refusal bar on corpus 1 is passed partly because the
  floor was fitted there.
- Total spend for this report: about $1.52 (see "Spend").

## 1. Answer-model bake-off (corpus 1, text mode, fixed retrieval)

Retrieval ran once (same database, same 108 contexts) and every model answered from the identical
contexts. Same Haiku grader, same floor (-3.0). Latency is the answer call only (p50 over questions
that reached the model); retrieval p50 was about 610 ms for all (the machine was shared with other
jobs, so latencies are noisy and not comparable to the earlier 476 ms).

| Model | Accuracy | Lookup | Table | Multihop | Superseded | Strict citation | Refusal | Wrong-doc | Cost / question | Answer p50 |
|---|---|---|---|---|---|---|---|---|---|---|
| anthropic/claude-haiku-5-5 | 75.9 | 96.0 | 88.9 | 59.1 | 33.3 | 75.2 | 91.7 | 0.0 | $0.00026 | 1.5 s |
| anthropic/claude-sonnet-5-5 | 76.8 | 96.0 | 94.4 | 59.1 | 33.3 | 77.5 | 91.7 | 0.0 | $0.00437 | 1.3 s |
| openai/gpt-6-luna | 77.8 | 96.0 | 94.4 | 59.1 | 42.9 | 80.0 | 91.7 | 10.8 | $0.00013 | 2.1 s |
| openai/gpt-6.1-terra | 77.8 | 96.0 | 88.9 | 59.1 | 42.9 | 82.7 | 91.7 | 8.4 | $0.00127 | 4.4 s |
| **openai/gpt-6.2-sol** | 76.8 | 96.0 | 94.4 | 59.1 | 33.3 | **85.1** | 91.7 | **0.0** | $0.00257 | 3.0 s |

Cost includes the grader calls. One question is 0.9 points of accuracy, so the five models are tied
on accuracy. What separates them is citation behaviour:

- Luna and Terra cite the wrong document on 8 to 11% of answered questions (table questions: 33 to 44%).
- Sol has the best strict citation precision (85.1%), 100% on multihop, 80.6% on table, and no
  wrong-document answers. Haiku and Sonnet are in between; Sonnet costs 17 times Haiku for +1 question.
- Refusal is identical for all five (91.7%): the 9 over-refusals are retrieval misses.
- **Chosen: Sol.** Lookups and multihop do not differ meaningfully between models, so one model serves
  both. Cost is about a quarter of a cent per question. Haiku is the cheap and fast alternative if
  cost or latency matters more than citations (1.5 s, one tenth the price, -10 points citation).

## 2. Extraction bake-off (corpus 1, scored against `world.yaml`)

Haiku outputs came from the cached graph run (129 raw replies); Luna ran on the current 133 chunks
(Luna calls escalate to Sonnet on bad output, as in the product). Entities are matched by qualified
name (normalised) within the types world.yaml knows (Organisation, Person, Project, UnitType): 86
true entities. Precision is the share of distinct extracted names (of those types) that are true names.

| Model | Entity recall | Entity precision | Revision-notice facts with the right effective date | Invalid or escalated | Cost |
|---|---|---|---|---|---|
| anthropic/claude-haiku-5-5 | 86/86 (100%) | 93.5% (86 of 92 names) | 8/8 (2026-10-01 and 2026-11-01 as in the notice) | 0 invalid; 1 of 130 escalated to Sonnet (graph run) | $0.0756 (graph run; cached replies sum to $0.0675) |
| openai/gpt-6-luna | 86/86 (100%) | 91.5% (86 of 94 names) | 8/8 | 0 invalid; 5 of 133 escalated to Sonnet | $0.0431 (includes the escalations) |

- The two are equal on recall and on dated price facts. Luna is 43% cheaper but escalates 5 times
  more often and writes slightly noisier names (for example "Skyline Heights, Pune").
- **Chosen: Haiku** (higher precision, rarely escalates, already the model behind the graph numbers).
  Luna is a viable cheaper substitute. It only matters if the graph is switched on.
- Not done: a resolution-quality rebuild of Luna's graph (it needs a full graph ingest into a scratch
  database; skipped to stay cheap). Haiku's resolution figures are in section "Graph against text".
- Haiku's cached run covers 129 chunks, Luna's 133: the chunker was changed after the cached run, so
  the two sets differ by 4 chunks.

## 3. Contextual-line ablation (corpus 1, text mode, Haiku answers, scratch database)

Haiku wrote one line per chunk (133 lines, $0.0111, from the whole document plus the chunk). The line
was added to the embedded text and to the keyword index only (the model never sees it). Same database,
same chunks, before and after.

| | Accuracy | Lookup | Table | Multihop | hit@ctx | Strict citation | Refusal |
|---|---|---|---|---|---|---|---|
| Without | 74.1 | 96.0 | 83.3 | 59.1 | 76.1 | 75.7 | 91.7 |
| With | 73.2 | 96.0 | 88.9 | 45.5 | 71.7 | 79.0 | 88.9 |

**Off.** It lowers hit@ctx (-4.4 points) and multihop accuracy (-13.6), and the line costs money and
an extra ingest step. (Haiku answers vary by about two questions between identical runs: this "without"
run scored 74.1 where the bake-off run scored 75.9.)

## 4. Held-out runs (default configuration, text mode)

Never used for tuning. Database: `zerolag_knowledge_held`; embeddings local (no ingest cost); answer
model Sol; grader Haiku. Corpus 2 answer keys name documents by path relative to `documents/`; the
harness now matches on that path.

| Corpus | Type | n | Accuracy | Strict citation | Refusal correct | hit@ctx | Wrong-doc |
|---|---|---|---|---|---|---|---|
| 2 (SEC 10-Ks) | lookup | 16 | 75.0 | 64.1 | 81.2 | 81.2 | 0.0 |
| | table | 10 | 100.0 | 73.3 | 100.0 | 100.0 | 0.0 |
| | multihop | 8 | 37.5 | 66.7 | 37.5 | 12.5 | 0.0 |
| | unanswerable | 7 | 100.0 | - | 100.0 | - | - |
| | **all** | 41 | **78.0** | **68.0** | **80.5** | 70.6 | **0.0** |
| 3 (HotpotQA) | multihop | 50 | **84.0** | **99.3** | **98.0** | 98.0 | **0.0** |

Cost: corpus 2 $0.285 ($0.0069 per question; 10-K pages are large), corpus 3 $0.199. Retrieval
latency p50: corpus 2 2067 ms (3 documents, 447 pages, shared machine), corpus 3 1138 ms.

- Corpus 2: 8 answerable questions were refused (6 had none of their source pages in context, for 10-K
  tables and notes the chunker/search did not surface; hit@ctx 12.5% on multihop). One answered wrong
  (Duolingo total bookings). Every other answered question was correct.
- Corpus 3 is easier for retrieval (short Wikipedia-style documents) and passes the multihop bar
  on its own, but it is a different kind of text from the business documents the product targets.

## 5. Open risks

- **Relevance floor.** Fitted on corpus 1 (margin 0.19 to the lowest answerable score) and never fires
  on real 10-Ks. The refusal bar on corpus 1 is flattered by it; on corpus 2 refusals depend on the
  model alone. The floor needs a per-corpus or per-question-type approach, or removal.
- **Entity merging and resolution** were tuned on corpus 1 (the distinguishing-token merge block, the
  unique-name tier). They have not been run on corpus 2 or 3, and the graph is off by default.
- **Routing words** (graph mode's multihop and time-sensitive word lists) were written after seeing the
  corpus-1 questions. The superseded gain they produce is not independently confirmed.
- **Latency.** Retrieval p50 was 468 to 610 ms on corpus 1 (target 400 ms) and 1.1 to 2.1 s on the held-out
  sets, with other jobs sharing the CPU. The answer call adds 1.3 to 4.4 s depending on the model. The
  target is not met; reranker depth and hybrid candidates are the first things to cut.
- **Table citation precision** is low: 80.6% for Sol, 48 to 65% for the other models, 73% on corpus 2.
  Models cite extra passages next to the one that holds the number.
- **Retrieval misses cap accuracy.** Superseded questions (the revision notice never reaches the
  model in 12 of 21) and 10-K multihop (hit@ctx 12.5%) fail before the model is involved.
- **Run-to-run noise.** Single runs; Haiku varies by about two questions between identical runs, so
  differences under 3 points between models or settings are not evidence.
- **Sol as default** costs about 10 times Haiku per question and is 1.5 s slower; chosen for citations.
- Not run: GLiNER and RAGAS experiments (optional in the brief; no budget or need).

## Spend

Extraction bake-off $0.043 (Haiku was cached) + answer bake-off $0.930 + contextual ablation $0.068
(lines $0.011, two Haiku runs $0.057) + held-out corpus 2 $0.285 and corpus 3 $0.199 = **about $1.52**
(cap $3.50).

Files: `zerolag_knowledge/evals/bakeoff.py` (answers, extraction), `zerolag_knowledge/evals/ctxline.py`
(ablation, scratch database only). Raw results in `evals/results/` (git-ignored).

---

# History


## Text baseline, corpus 1 (2026-12-01)

Command: `uv run zk eval --corpus corpus1 --mode text` (from `services/knowledge`; it runs on the `zerolag_knowledge_eval` database and refuses the dev one).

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
  `ZEROLAG_KNOWLEDGE_EVAL_DATABASE_URL=…/zerolag_knowledge_eval uv run zk eval --corpus corpus1 --mode text|graph` (the default).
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
- Commands (eval database `zerolag_knowledge_eval`): `zk eval --corpus corpus1 --mode text`, then `--mode graph`.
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

## Plan 2 Task 2: second-pass retrieval (frozen configuration; REJECTED)

Code is merged behind `ZEROLAG_KNOWLEDGE_TWO_PASS` (default false, `KnowledgeSettings.two_pass`).
Frozen settings, fixed before any run and not tuned on corpora 2 or 3:

- salient terms: capitalised multi-word names (2 to 5 tokens) and numbers with units, from the top 3
  reranked passages, not already in the question (case-insensitive); at most 6 terms;
- second query = question + " " + terms; both candidate lists fused with RRF (k=60), then one rerank;
- scope applied in the SQL of both passes;
- trigger (commit 47cc0a6): an explicit multi-step cue (comparison or aggregation words, "which ... that/who",
  two or more separate capitalised names; "no entity" is NOT a cue) or first-pass top rerank score <
  per-KB floor + 2.0;
- the refusal floor and the trigger both see the FIRST-pass top score (the floor is calibrated on it);
- each result row records `two_pass` (whether the second pass ran).

Run from `services/knowledge`. Baselines for corpora 2 and 3 (`evals/baseline-corpus2.json`,
`evals/baseline-corpus3.json`) were created in Task 1.
Each command needs the gateway token and costs a few cents (answer and grading calls).

```bash
# Corpus 1 (development set; the only set used for tuning)
ZEROLAG_KNOWLEDGE_EVAL_DATABASE_URL=postgresql+asyncpg://zerolag:zerolag@localhost:5432/zerolag_knowledge_eval \
  uv run zk eval --corpus corpus1 --mode text --compare evals/baseline-corpus1.json

# Corpora 2 and 3 (held out; run once each, frozen settings)
ZEROLAG_KNOWLEDGE_EVAL_DATABASE_URL=postgresql+asyncpg://zerolag:zerolag@localhost:5432/zerolag_knowledge_held \
  uv run zk eval --corpus corpus2 --mode text --compare evals/baseline-corpus2.json
ZEROLAG_KNOWLEDGE_EVAL_DATABASE_URL=postgresql+asyncpg://zerolag:zerolag@localhost:5432/zerolag_knowledge_held \
  uv run zk eval --corpus corpus3 --mode text --compare evals/baseline-corpus3.json
```

Decision rule (plan, step 5): keep only if corpus 1 multihop improves and neither held-out set
regresses by more than 2 points on any headline metric; otherwise set `two_pass` default to false
(or revert) and record the numbers here as "second-pass retrieval rejected".

### Results (2026-12-01, frozen configuration, one run per corpus, per-KB floors)

Cost $0.2867 + $0.1606 + $0.0997 = $0.547. All three `--compare` runs passed (no headline metric more
than 2 points worse), but the keep rule needs corpus-1 multihop to improve, and it did not.

| Corpus | accuracy | strict citation | refusal | wrong-doc | multihop acc | triggered | latency p50 / p95 ms |
|---|---|---|---|---|---|---|---|
| 1 (dev, 108 q) | 76.8 -> 77.8 | 85.1 -> 87.2 | 91.7 -> 91.7 | 0.0 -> 0.0 | 59.1 -> 59.1 (n=22) | 51 of 108 | 609 / 1202 -> 915 / 1788 |
| 2 (held, 41 q) | 75.6 -> 80.5 | 67.3 -> 66.7 | 80.5 -> 82.9 | 0.0 -> 0.0 | 25.0 -> 50.0 (n=8) | 23 of 41 | 1222 / 1296 -> 2239 / 2546 |
| 3 (held, 50 q) | 88.0 -> 88.0 | 99.3 -> 98.6 | 96.0 -> 98.0 | 0.0 -> 0.0 | 88.0 -> 88.0 (n=50) | 28 of 50 | 1249 / 1720 -> 1122 / 2445 |

Corpus-1 gains came from `superseded` (33.3 -> 38.1, one question), not multihop; 18 of 22 multihop
questions triggered the second pass and none changed outcome. Corpus-2's multihop gain is 2 of 8
questions (n too small), and latency roughly doubled there. Verdict: rejected by the plan's rule;
`two_pass` stays in the code, default off.

## Plan 2 Task 3: dated content and table-row citations (KEPT)

Code `852e704`. Frozen settings (committed before the held-out runs; tuned on corpus 1 only, one
prompt change after the first corpus-1 run):

- dates: our own regex set (no date library); a full date (day, month, year or ISO) counts only
  next to a cue ("effective", "w.e.f.", "with effect from", "revised on", "issued", "updated on",
  "valid from"), or anywhere in a chunk that has an "Effective from" column. A chunk's date is
  the latest it states; a document's date is its latest chunk date, and only when at most 2
  chunks state one (a filing with dates scattered through it has none);
- retrieval (`KnowledgeSettings.dated`, default on): a question with price, rate, cost, fee,
  current, latest, today, quote... intent adds up to 2 dated chunks from a keyword query (OR of
  the question's terms) restricted to dated chunks, each of which must clear the KB's relevance
  floor on its own rerank score; where two passages from different documents both carry a date
  and share at least 60% of the smaller one's terms, the newer goes first; passages are tagged
  "(dated YYYY-MM-DD)", a chunk's own date else its document's;
- answer prompt: newest value wins and the earlier one is named as "the earlier ..."; the model
  may cite `[n:r]` (passage n, row r; table data rows are shown as "(r1)", "(r2)"); an unknown
  row is stripped (the passage stays cited); the harness scores `[n:r]` as that row's page.

| Corpus | accuracy | strict citation | refusal | wrong-doc | superseded acc | table acc / strict cite |
|---|---|---|---|---|---|---|
| 1 (dev, 108 q) | 76.8 -> 89.8 | 85.1 -> 93.6 | 91.7 -> 91.7 | 0.0 -> 0.0 | 33.3 -> 100.0 | 94.4 -> 94.4 / 80.6 -> 83.3 |
| 2 (held, 41 q) | 75.6 -> 78.0 | 67.3 -> 72.4 | 80.5 -> 80.5 | 0.0 -> 0.0 | n/a | 100 -> 100 / 80.0 |
| 3 (held, 50 q) | 88.0 -> 88.0 | 99.3 -> 98.6 | 96.0 -> 98.0 | 0.0 -> 0.0 | n/a | n/a |

- Decision: kept. Corpus-1 superseded and accuracy up, no held-out headline down by more than
  0.7 points; all three `--compare` runs pass.
- The first corpus-1 run (before the prompt line "say plainly that it is the earlier one") already
  had the revision notice in context for 100% of superseded questions (hit@ctx 42.9 -> 100) and the
  right value in every answer, but scored 38.1% because "up from INR 82.5 lakh" is not one of the
  grader's replaced-value markers. The prompt line is what moved it to 100%. Part of that gain is
  therefore wording the grader recognises; the retrieval gain is real.
- Table citations: the corpus-1 table misses are not page-level. The model cites the price-list
  sheet row as well as the brochure page (both state the value; only the brochure is the key), so
  `[n:r]` cannot change them; corpus 1 has no table that continues across pages. The per-row page
  map only changes the cited unit for a table that spans pages. Treat the table citation gain
  (80.6 -> 83.3) as noise.
- Latency: corpus 1 p50 485 ms (baseline 609 ms), p95 911 ms; corpus 2 p50 1256 ms; corpus 3
  p50 654 ms.
- Existing eval databases were backfilled from stored text (1.5 s, no re-ingest, no model call):
  chunk and document dates parsed from chunk text; `row_units` for table chunks set to the
  chunk's page for every row. True per-row pages exist only for documents ingested from now on.
- Spend: $0.349 + $0.353 (corpus 1, two runs) + $0.303 + $0.209 = $1.214.
- Results: `20261201T232126.json` and `20261201T232437.json` (corpus 1), `20261201T232724.json`
  (corpus 2), `20261201T232911.json` (corpus 3).

### Plan 2 Task 3 after review (code 45e912f; supersedes the table above)

- **Grader fix.** `_MARK_NEAR` did not know "up from X", "down from X", "revised/increased/
  reduced from X" or "from X to Y", so correct superseded answers ("86 lakh, up from 82.5
  lakh") were marked wrong. The grader now accepts these when the stale value is right after
  the change word or between "from" and "to". The three baseline files were re-scored offline
  with `python -m zerolag_knowledge.evals.rescore` (no model calls) and committed: corpus 1
  accuracy 76.8 -> 78.7 (superseded 33.3 -> 42.9); corpus 2 and 3 unchanged. All comparisons
  below use the re-scored baselines.
- **Where the superseded gain comes from.** Retrieval: the revision notice is now in context for
  every superseded question (hit@ctx 42.9 -> 100). The prompt line asking the model to say "the
  earlier ..." is kept because the spec asks for the earlier value to be named, but it is not
  credited with the gain: with the fixed grader the answers already scored.
- Code changes: added dated chunks merge by rerank score (no prepending); dates after "after",
  "beginning", "before", "until", "fiscal years", "for periods" are ignored; day-first
  DD-MM-YYYY, DD.MM.YYYY and DD/MM/YYYY read after a cue; chunk dates are dropped for a document
  with more than 2 dated chunks (filing boilerplate); prompt no longer says "whose effective date
  has been reached".

| Corpus | accuracy | strict citation | refusal | wrong-doc | superseded acc | hit@ctx strict |
|---|---|---|---|---|---|---|
| 1 (dev) | 78.7 -> 89.8 | 85.1 -> 93.7 | 91.7 -> 91.7 | 0 -> 0 | 42.9 -> 100 | 76.1 -> 89.1 |
| 2 (held) | 75.6 -> 78.0 | 67.3 -> 73.1 | 80.5 -> 80.5 | 0 -> 0 | n/a | 70.6 -> 70.6 |
| 3 (held) | 88.0 -> 90.0 | 99.3 -> 99.3 | 96.0 -> 98.0 | 0 -> 0 | n/a | 98.0 -> 98.0 |

Decision: kept (no held-out headline down). Corpus 1 table strict citation 81.2, unchanged in
substance (noise). Corpus-1 latency p50 476 ms; the corpus-2/3 latencies in these runs (7.4 s and
0.8 s) were taken while another job loaded the machine and are not comparable.
Spend $0.353 + $0.308 + $0.208 = $0.869. Results: `20261201T233756.json` (corpus 1),
`20261201T235850.json` (corpus 2), `20261202T000146.json` (corpus 3). The gateway container was
re-pointed at another database mid-run, so corpus 2 and 3 ran against a local API instance on
the dev database.
