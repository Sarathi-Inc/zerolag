# The platform's own services, from one image: the gateway (`agent-gateway`), the worker
# (`agent-worker serve`) and the migration job (`platform-db migrate`). ADR 0012 §8, #143.
# Build from the repository root:
#   docker build -f deploy/platform/Dockerfile -t agent-builder .

FROM ghcr.io/astral-sh/uv:0.7.8 AS uv

# The vetted piece bundles, built from source at their pinned commits and checked
# against connectors/pieces.lock, exactly as runtime/piece-runtime/Dockerfile does: the
# gateway packages a published version's pieces from these (#235).
FROM node:22.23.4-bookworm-slim AS pieces
RUN apt-get update \
  && apt-get install -y --no-install-recommends git python3 ca-certificates \
  && rm -rf /var/lib/apt/lists/*
WORKDIR /src
COPY licenses.toml ./
COPY scripts/build_pieces.py scripts/check_licenses.py scripts/
COPY connectors/pieces.lock connectors/
COPY connectors/pieces connectors/pieces
RUN python3 scripts/build_pieces.py

FROM python:3.13.18-slim-bookworm AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1 UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /src
COPY pyproject.toml uv.lock ./
COPY packages ./packages
RUN uv sync --frozen --no-dev --no-editable --package agent-gateway \
 && mkdir -p /out \
 # cosign, pinned and checked against its SHA-256 (agent_packaging/tools.py): signing
 # packages at publish, and verifying them before a run (#235)
 && /app/.venv/bin/python -c "import shutil, agent_packaging.tools as t; shutil.copy(t.cosign(fetch=True), '/out/cosign')"

FROM python:3.13.18-slim-bookworm
LABEL org.opencontainers.image.title="agent-builder" \
      org.opencontainers.image.description="Agent Builder: the gateway, the worker and migrations" \
      org.opencontainers.image.licenses="Apache-2.0" \
      org.opencontainers.image.source="https://github.com/Sarathi-Inc/agent-builder"
RUN python -m pip uninstall --yes --quiet pip setuptools wheel 2>/dev/null || true; \
    rm -rf /usr/local/lib/python3.13/site-packages/pip* \
           /usr/local/lib/python3.13/site-packages/setuptools* /usr/local/bin/pip*
COPY --from=build /app/.venv /app/.venv
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    GATEWAY_HOST=0.0.0.0 GATEWAY_PORT=8480
# The reviewed connector catalog, the pieces lock, models and rates, as defaults the
# gateway and workers read: a deployment may mount its own over them (ADR 0017, #222).
COPY connectors/catalog /etc/agent-builder/catalog
COPY connectors/pieces.lock /etc/agent-builder/pieces.lock
COPY --from=pieces /src/runtime/piece-runtime/pieces /etc/agent-builder/pieces
COPY connectors/pieces /etc/agent-builder/pieces-meta
COPY --from=build --chmod=0755 /out/cosign /usr/local/bin/cosign
COPY deploy/model-proxy/models.yaml deploy/model-proxy/rates.yaml /etc/agent-builder/
ENV GATEWAY_CATALOG=/etc/agent-builder/catalog \
    CONNECTOR_CATALOG=/etc/agent-builder/catalog \
    PIECES_LOCK=/etc/agent-builder/pieces.lock \
    AGENT_BUILDER_COSIGN=/usr/local/bin/cosign \
    GATEWAY_RATES=/etc/agent-builder/rates.yaml \
    GATEWAY_MODELS=/etc/agent-builder/models.yaml
RUN useradd --system --uid 10001 --no-create-home agent-builder
USER 10001
EXPOSE 8480
# Each service sets its own command and health check (deploy/compose).
CMD ["agent-gateway"]
