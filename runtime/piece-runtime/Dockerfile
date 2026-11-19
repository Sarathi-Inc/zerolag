# The piece runtime (ADR 0009 §2-3, issue #100). Build from the repository root:
#   docker build -f runtime/piece-runtime/Dockerfile -t agent-builder-piece-runtime .
#
# Stage 1 builds every adopted piece from source at its pinned commit and fails
# unless each bundle's SHA-256 matches connectors/pieces.lock. Stage 2 holds only
# the runtime, the verified bundles and the lock; it runs as an unprivileged user
# under Node's permission model (no child processes, no file writes).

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

FROM node:22.23.4-bookworm-slim
LABEL org.opencontainers.image.title="agent-builder-piece-runtime" \
      org.opencontainers.image.description="Runs vetted Activepieces piece actions for Agent Builder" \
      org.opencontainers.image.licenses="Apache-2.0 AND MIT" \
      org.opencontainers.image.source="https://github.com/Sarathi-Inc/agent-builder"
# The runtime has no npm dependencies and never installs any: npm, npx and corepack
# (and their own dependencies' vulnerabilities) aren't needed at run time.
RUN rm -rf /usr/local/lib/node_modules/npm /usr/local/lib/node_modules/corepack \
      /usr/local/bin/npm /usr/local/bin/npx /usr/local/bin/corepack
WORKDIR /app
COPY runtime/piece-runtime/package.json ./
COPY runtime/piece-runtime/src ./src
COPY connectors/pieces.lock ./pieces.lock
COPY --from=pieces /src/runtime/piece-runtime/pieces ./pieces
# Each piece's SBOM and licence report travel with the image (acceptance #36).
COPY connectors/pieces ./provenance
ENV PIECES_LOCK=/app/pieces.lock \
    PIECES_DIR=/app/pieces \
    PIECE_RUNTIME_HOST=0.0.0.0 \
    PIECE_RUNTIME_PORT=8484 \
    NODE_ENV=production
USER node
EXPOSE 8484
HEALTHCHECK --interval=10s --timeout=3s --retries=5 \
  CMD ["node", "-e", "fetch('http://127.0.0.1:8484/healthz').then(r => process.exit(r.ok ? 0 : 1), () => process.exit(1))"]
# /agent: an agent package's layer (ADR 0010 §1), whose PIECES_LOCK and PIECES_DIR
# point there, so a package runs only its own pieces.
CMD ["node", "--permission", "--allow-worker", "--allow-fs-read=/app", "--allow-fs-read=/agent", "src/server.js"]
