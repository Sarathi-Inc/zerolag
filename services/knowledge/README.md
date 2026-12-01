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
