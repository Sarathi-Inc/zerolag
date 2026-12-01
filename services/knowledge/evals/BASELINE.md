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
