# zerolag API. Build from the repo root:  docker compose build api
FROM ghcr.io/astral-sh/uv:python3.12-trixie-slim
# Playwright's bundled driver (Node) needs libatomic; the browser itself runs at Browserbase.
RUN apt-get update && apt-get install -y --no-install-recommends libatomic1 && rm -rf /var/lib/apt/lists/*

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Dependencies first, so source edits don't re-install them.
COPY pyproject.toml uv.lock ./
COPY services/zerolag/pyproject.toml services/zerolag/pyproject.toml
COPY services/knowledge/pyproject.toml services/knowledge/pyproject.toml
COPY services/ontology/pyproject.toml services/ontology/pyproject.toml
RUN uv sync --frozen --no-dev --package zerolag --no-install-workspace

# Source, migrations and the model catalog. Layout mirrors the repo, because
# Settings resolves config/models.yaml from the repo root.
COPY services/zerolag/zerolag services/zerolag/zerolag
COPY services/knowledge/zerolag_knowledge services/knowledge/zerolag_knowledge
COPY services/ontology/zerolag_ontology services/ontology/zerolag_ontology
COPY services/zerolag/migrations services/zerolag/migrations
COPY services/zerolag/alembic.ini services/zerolag/alembic.ini
COPY config config
COPY skills skills
COPY templates templates
RUN uv sync --frozen --no-dev --package zerolag

ENV PATH="/app/.venv/bin:$PATH"

RUN useradd --create-home --uid 10001 zerolag \
    && mkdir -p /var/lib/zerolag/knowledge && chown -R zerolag /var/lib/zerolag \
    && mkdir -p /home/zerolag/.cache && chown zerolag /home/zerolag/.cache
USER zerolag

EXPOSE 8000
# Apply migrations, then serve.
CMD ["sh", "-c", "alembic -c services/zerolag/alembic.ini upgrade head && exec uvicorn zerolag.app:create_app --factory --host 0.0.0.0 --port 8000 --timeout-graceful-shutdown 20"]
