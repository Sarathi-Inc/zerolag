# The gateway (ADR 0012, #137): the single entry point. Build from the repository root:
#   docker build -f deploy/gateway/Dockerfile -t agent-builder-gateway .

FROM ghcr.io/astral-sh/uv:0.7.8 AS uv

FROM python:3.13.18-slim-bookworm AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1 UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /src
COPY pyproject.toml uv.lock ./
COPY packages ./packages
RUN uv sync --frozen --no-dev --no-editable --package agent-gateway

FROM python:3.13.18-slim-bookworm
LABEL org.opencontainers.image.title="agent-builder-gateway" \
      org.opencontainers.image.description="Agent Builder's gateway: identity and the REST API" \
      org.opencontainers.image.licenses="Apache-2.0" \
      org.opencontainers.image.source="https://github.com/Sarathi-Inc/agent-builder"
RUN python -m pip uninstall --yes --quiet pip setuptools wheel 2>/dev/null || true; \
    rm -rf /usr/local/lib/python3.13/site-packages/pip* \
           /usr/local/lib/python3.13/site-packages/setuptools* /usr/local/bin/pip*
COPY --from=build /app/.venv /app/.venv
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    GATEWAY_HOST=0.0.0.0 GATEWAY_PORT=8480
RUN useradd --system --uid 10001 --no-create-home gateway
USER 10001
EXPOSE 8480
HEALTHCHECK --interval=10s --timeout=3s --retries=5 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8480/healthz', timeout=2)"]
CMD ["agent-gateway"]
