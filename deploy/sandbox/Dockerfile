# The sandbox launcher and gateway (ADR 0010 §4, issue #113). One image, two services:
#   agent-sandbox-launcher  the only service given the container runtime's socket
#   agent-sandbox-gateway   no socket, no secrets; forwards worker calls to sandboxes
# Build from the repository root:
#   docker build -f deploy/sandbox/Dockerfile -t agent-builder-sandbox .

FROM ghcr.io/astral-sh/uv:0.7.8 AS uv

FROM python:3.13.18-slim-bookworm AS build
COPY --from=uv /uv /usr/local/bin/uv
# The venv is built where it will live: its scripts' shebangs name this path.
ENV UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1 UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /src
COPY pyproject.toml uv.lock ./
COPY packages ./packages
RUN uv sync --frozen --no-dev --no-editable --package agent-sandbox \
 && mkdir -p /out \
 # cosign, pinned and checked against its SHA-256 (agent_packaging/tools.py)
 && /app/.venv/bin/python -c "import shutil, agent_packaging.tools as t; shutil.copy(t.cosign(fetch=True), '/out/cosign')"

FROM python:3.13.18-slim-bookworm
LABEL org.opencontainers.image.title="agent-builder-sandbox" \
      org.opencontainers.image.description="Agent Builder's sandbox launcher and gateway" \
      org.opencontainers.image.licenses="Apache-2.0" \
      org.opencontainers.image.source="https://github.com/Sarathi-Inc/agent-builder"
COPY --from=build /app/.venv /app/.venv
# Any user runs it: on Kubernetes the launcher is uid 1000, not root (#232).
COPY --from=build --chmod=0755 /out/cosign /usr/local/bin/cosign
ENV PATH=/app/.venv/bin:$PATH \
    AGENT_BUILDER_COSIGN=/usr/local/bin/cosign \
    PYTHONUNBUFFERED=1
RUN useradd --system --uid 10001 --no-create-home sandbox
# The gateway runs as this user. The launcher runs as root, because it needs the
# container runtime's socket, which is root-equivalent anyway: give it nothing else.
USER 10001
EXPOSE 8485 8486
CMD ["agent-sandbox-gateway"]
