# The renderer (ADR 0019 §6, #246): a reviewed HTML template and a run's data, as a PDF,
# with WeasyPrint. It reaches no network: its fetcher serves only `data:` URLs, and it
# runs on a network that reaches nothing. Its fonts are bundled (DejaVu).
# Build from the repository root:
#   docker build -f deploy/renderer/Dockerfile -t agent-builder-renderer .

FROM ghcr.io/astral-sh/uv:0.7.8 AS uv

FROM python:3.13.18-slim-bookworm AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1 UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /src
COPY pyproject.toml uv.lock ./
COPY packages ./packages
RUN uv sync --frozen --no-dev --no-editable --package agent-renderer \
 # Pyphen's code only, never its dictionaries: they have licences of their own (ADR 0021).
 && rm -rf /app/.venv/lib/python3.13/site-packages/pyphen/dictionaries \
 && mkdir /app/.venv/lib/python3.13/site-packages/pyphen/dictionaries

FROM python:3.13.18-slim-bookworm
LABEL org.opencontainers.image.title="agent-builder-renderer" \
      org.opencontainers.image.description="Agent Builder: PDFs from reviewed templates, with no network" \
      org.opencontainers.image.licenses="Apache-2.0" \
      org.opencontainers.image.source="https://github.com/Sarathi-Inc/agent-builder"
# Pango (WeasyPrint's text layout) and the one font family it may use.
RUN apt-get update \
  && apt-get install -y --no-install-recommends \
       libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0 fonts-dejavu-core \
  && rm -rf /var/lib/apt/lists/* \
  && python -m pip uninstall --yes --quiet pip setuptools wheel 2>/dev/null || true; \
  rm -rf /usr/local/lib/python3.13/site-packages/pip* \
         /usr/local/lib/python3.13/site-packages/setuptools* /usr/local/bin/pip*
COPY --from=build /app/.venv /app/.venv
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    RENDERER_PORT=8090 XDG_CACHE_HOME=/tmp/cache
RUN useradd --system --uid 10001 --no-create-home renderer
USER 10001
EXPOSE 8090
HEALTHCHECK --interval=10s --timeout=3s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8090/healthz', timeout=2)"
ENTRYPOINT ["agent-renderer"]
