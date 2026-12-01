# zerolag_knowledge

Knowledge engine for Zerolag: schema, scopes, ingest and retrieval (Postgres + pgvector).
English-only text search; embedding dimension 768.

Tests need Postgres with pgvector on localhost:5432 (`pgvector/pgvector:pg17`). The
`zerolag_knowledge_test` database is created on demand by the test fixture.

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
