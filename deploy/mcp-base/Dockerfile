# The base for a custom connector's stdio MCP server (ADR 0010 §7, #115). Build from
# the repository root:
#   docker build -f deploy/mcp-base/Dockerfile -t agent-builder-mcp-base .
#
# It holds Python 3.13, the MIT MCP SDK, and the MCP host (packages/mcp-host), which
# is the entrypoint: in a run's sandbox it starts the server once per call over stdio.
# A server image adds its code and says how to start it:
#
#   FROM agent-builder-mcp-base@sha256:...
#   COPY server.py /server/server.py
#   ENV MCP_SERVER_COMMAND='["python", "/server/server.py"]'
#
# Then it's pushed, signed with the package key, and pinned by digest in the agent
# packages that use it (packages/packaging).

FROM ghcr.io/astral-sh/uv:0.7.8 AS uv

FROM python:3.13.18-slim-bookworm AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1 UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /src
COPY pyproject.toml uv.lock ./
COPY packages ./packages
RUN uv sync --frozen --no-dev --no-editable --package agent-mcp-host

FROM python:3.13.18-slim-bookworm
LABEL org.opencontainers.image.title="agent-builder-mcp-base" \
      org.opencontainers.image.description="The base for Agent Builder custom connectors' stdio MCP servers" \
      org.opencontainers.image.licenses="Apache-2.0 AND MIT" \
      org.opencontainers.image.source="https://github.com/Sarathi-Inc/agent-builder"
# Nothing is installed at run time: pip and setuptools (and their vendored libraries'
# vulnerabilities) aren't needed. The server's dependencies come with its image.
RUN python -m pip uninstall --yes --quiet pip setuptools wheel 2>/dev/null || true; \
    rm -rf /usr/local/lib/python3.13/site-packages/pip* \
           /usr/local/lib/python3.13/site-packages/setuptools* \
           /usr/local/bin/pip*
COPY --from=build /app/.venv /app/.venv
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    MCP_HOST_PORT=8484
RUN useradd --system --uid 10001 --no-create-home mcp
USER 10001
EXPOSE 8484
HEALTHCHECK --interval=10s --timeout=3s --retries=5 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8484/healthz', timeout=2)"]
ENTRYPOINT ["agent-mcp-host"]
