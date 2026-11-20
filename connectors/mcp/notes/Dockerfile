# The Notes example as a stdio MCP server image, for a run's sandbox (#115). Build
# from the repository root, after deploy/mcp-base:
#   docker build -f connectors/mcp/notes/Dockerfile -t agent-builder-mcp-notes .
# Accepted API keys come from NOTES_API_KEYS, which a deployment sets through
# MCP_SERVER_ENV when it builds its own image from this one.
ARG BASE=agent-builder-mcp-base:dev
FROM ${BASE}
COPY connectors/mcp/notes/server.py /server/server.py
ENV MCP_SERVER_COMMAND='["python", "/server/server.py"]'
