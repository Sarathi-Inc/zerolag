# The model proxy (ADR 0011, #125): the only route to model providers. Build from the
# repository root:
#   docker build -f deploy/model-proxy/Dockerfile -t agent-builder-model-proxy .

FROM ghcr.io/astral-sh/uv:0.7.8 AS uv

FROM python:3.13.18-slim-bookworm AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1 UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /src
COPY pyproject.toml uv.lock ./
COPY packages ./packages
RUN uv sync --frozen --no-dev --no-editable --package agent-model-proxy

FROM python:3.13.18-slim-bookworm
LABEL org.opencontainers.image.title="agent-builder-model-proxy" \
      org.opencontainers.image.description="Agent Builder's model proxy" \
      org.opencontainers.image.licenses="Apache-2.0" \
      org.opencontainers.image.source="https://github.com/Sarathi-Inc/agent-builder"
RUN python -m pip uninstall --yes --quiet pip setuptools wheel 2>/dev/null || true; \
    rm -rf /usr/local/lib/python3.13/site-packages/pip* \
           /usr/local/lib/python3.13/site-packages/setuptools* /usr/local/bin/pip*
COPY --from=build /app/.venv /app/.venv
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    MODEL_PROXY_HOST=0.0.0.0 MODEL_PROXY_PORT=8487 \
    MODEL_CATALOG=/etc/agent-builder/models.yaml
# The reviewed model catalog, as a default: a deployment may mount its own (ADR 0017).
COPY deploy/model-proxy/models.yaml /etc/agent-builder/models.yaml
RUN useradd --system --uid 10001 --no-create-home modelproxy
USER 10001
EXPOSE 8487
HEALTHCHECK --interval=10s --timeout=3s --retries=5 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8487/healthz', timeout=2)"]
CMD ["agent-model-proxy"]
