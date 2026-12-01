# zerolag_knowledge

Knowledge engine for Zerolag: schema, scopes, ingest and retrieval (Postgres + pgvector).
English-only text search; embedding dimension 768.

Tests need Postgres with pgvector on localhost:5432 (`pgvector/pgvector:pg17`). The
`zerolag_knowledge_test` database is created on demand by the test fixture (set
`ZEROLAG_KNOWLEDGE_TEST_DATABASE_URL` to use another).

Tests marked `slow` load the real Docling and embedding models (downloaded once). `scripts/check`
runs `pytest -m "not slow"` so it passes on a machine without the models; set
`ZEROLAG_KNOWLEDGE_SLOW=1` to run the full suite there.

## Evals

Eval tools (`zk eval`, the bake-off, `evals/ctxline.py`) run only on `zerolag_knowledge_eval`
(`ZEROLAG_KNOWLEDGE_EVAL_DATABASE_URL`) and refuse the dev database `zerolag`.
`zk eval --compare evals/baseline-corpus1.json` exits non-zero when a headline metric (accuracy,
strict citation precision, refusal, strict hit@ctx, wrong-doc rate) is more than 2 points worse
than that stored results file (corpus 1, text mode, `openai/gpt-6.2-sol`: the default
configuration). It makes real model calls.

## Dependency licences

| Dependency | Licence |
|---|---|
| SQLAlchemy | MIT |
| asyncpg | Apache-2.0 |
| pgvector (Python) | MIT |
| pgvector (Postgres extension) | PostgreSQL Licence |
| Pydantic, pydantic-settings | MIT |
| pytest, pytest-asyncio (dev) | MIT / Apache-2.0 |
| reportlab (dev, corpus rendering) | BSD |
| python-docx (dev) | MIT |
| openpyxl (dev) | MIT |
| Pillow (dev) | MIT-CMU (HPND) |
| pypdf (dev) | BSD-3-Clause |
| PyYAML (dev) | MIT |
| Docling, docling-core, docling-ibm-models | MIT |
| BAAI/bge-reranker-base (reranker weights, via fastembed) | MIT |
| RapidOCR (OCR engine) + onnxruntime | Apache-2.0 / MIT |
| PyTorch, torchvision (pulled in by Docling; CPU) | BSD-3-Clause |
| fastembed | Apache-2.0 |
| httpx | BSD-3-Clause |
| rapidfuzz | MIT |
| numpy | BSD-3-Clause |
| SciPy | BSD-3-Clause |
| nomic-embed-text-v1.5 (model weights) | Apache-2.0 |
| openpyxl, pypdf | MIT / BSD-3-Clause |
| SEC 10-K filings (corpus 2 test data) | US government public record |
| HotpotQA slice (corpus 3 test data; Wikipedia text) | CC BY-SA 4.0 |

## Upgrading an existing dev volume

After switching the compose image to `pgvector/pgvector:pg17`, the new image's glibc differs
from the old one. For each of `template1`, `postgres`, `zerolag`, `zerolag_test`,
`zerolag_eval`, run:

```sql
ALTER DATABASE <db> REFRESH COLLATION VERSION;
REINDEX DATABASE <db>;
```

## Corpus 1 (quality yardstick)

`zerolag_knowledge/evals/corpus1/` renders a fictional developer, Corvane Developers
(`world.yaml`), into 20 documents in `evals/corpus1/documents/` and writes the answer key
`evals/corpus1/answers.jsonl` (about 100 questions). Regenerate with
`uv run python -m zerolag_knowledge.evals.corpus1`; both outputs are checked in and
`tests/test_corpus1.py` checks they are current.

- `unit_label`: PDF page number ("3"); DOCX, Markdown and HTML heading path joined with
  " › "; XLSX `Sheet!r<row>` (header is r1); scanned PNG "1".
- `evals/corpus1/_truth/` holds the text drawn onto the scanned page (the test cannot OCR).
  It is not a document: do not ingest it.
- `accept`: a correct answer contains one entry (every entry for `contradiction`).

## Ingest

`ingest(session, kb_id, path, embedder=...)` parses, chunks, embeds and stores one file.

- **Parsing**: Docling for PDF, DOCX, HTML, Markdown and images; pypdf is the fallback for
  PDFs Docling cannot read; XLSX/CSV rows are read directly (one `"Col: val | Col: val"`
  block per row, unit `Sheet!r<row>`, header is row 1); `.txt` is plain paragraphs.
- **OCR**: RapidOCR on onnxruntime (Apache-2.0), pinned in `parse.get_converter`. Docling's
  default "auto" choice picks Apple's OCR on macOS and a different engine elsewhere, so it is
  pinned for the same output everywhere. Tesseract is not used. A page with under 20 readable
  characters sets the document quality to `low` (`LOW_QUALITY_MESSAGE`).
- **Chunking**: Docling's `HybridChunker` (about 600 tokens, counted as 4 characters per
  token; peers merge only inside one heading path). Tables are serialized as Markdown, one line
  per row, so an over-long table splits between rows with its header repeated, never inside a
  row. A table continued on the next PDF page is cited per page. Spreadsheet rows are grouped
  by our own code under the same budget, never split; the chunk's unit is its first row and
  its header text records the row range.
- **Citation units**: PDF/image page number ("3"); DOCX/HTML/Markdown the heading path joined
  with " › "; XLSX "Sheet!r12".
- **Re-upload**: same sha256 in a knowledge base returns the existing document; same filename
  with new content creates version+1, deletes the old chunks and marks the old document
  `superseded_by`, in one transaction. A failed new version replaces nothing.
- **Models** are downloaded once into `ZEROLAG_KNOWLEDGE_MODEL_CACHE_DIR`
  (default `~/.cache/zerolag/docling`); RapidOCR keeps its small models inside its package.
  Tests marked `slow` load them (they run by default).

## Inference in-process

`FastEmbedder` and `FastReranker` load their models lazily and hold them in memory. Keep one of
each per process and reuse it. Calls run through `asyncio.to_thread`, so they do not block the
event loop. `FastReranker` scores only the top `rerank_depth` (default 20) fused candidates.

## Credits

The extraction prompt in `zerolag_knowledge/graph/extract.py` is adapted from
[LightRAG](https://github.com/HKUDS/LightRAG) (MIT licence), `lightrag/prompt.py` at commit
`58a0b4f` (2026-09-01).

The graph-ranked retrieval step in `zerolag_knowledge/retrieve/ppr.py` (Personalised PageRank over
entity and passage nodes, HippoRAG 2's seed and passage-node weighting, damping 0.5) is adapted
from [HippoRAG](https://github.com/OSU-NLP-Group/HippoRAG) (MIT licence),
`src/hipporag/HippoRAG.py` (`graph_search_with_fact_entities`, `run_ppr`) at commit `d5c8329`
(2026-10-06). SciPy (BSD-3-Clause) runs the power iteration.

Graph round 2 (`retrieve/facts.py`, `retrieve/graph.py::hipporag_rank`) follows HippoRAG 2's
`retrieve` at the same commit: query-to-fact scoring over embedded triples (min-max
normalised), `linking_top_k` 5, entity seeds = fact score / passages mentioning the entity,
dense passage seeds × 0.05 over the top 200 passages, damping 0.5, passages ranked by PPR. The
LLM fact filter is replaced by the local cross-encoder.
