# The builder UI (ADR 0013 §7, #167), as the local stack serves it. Built in stages: the
# image holds only Next's standalone server and its static files, and runs as a user
# without privileges.
FROM node:24.22.3-alpine@sha256:116b800c3754b440ee0aa3ed2f20f5bf3d99a554bfd9adeea09ea8017f6e85f5 AS build
ENV NEXT_TELEMETRY_DISABLED=1
WORKDIR /app
RUN corepack enable
COPY package.json pnpm-lock.yaml .npmrc ./
RUN pnpm install --frozen-lockfile
COPY . .
# Sign-in settings are compiled into the browser code: the realm the browser reaches.
ARG NEXT_PUBLIC_OIDC_AUTHORITY=http://127.0.0.1:8180/realms/agent-builder
ARG NEXT_PUBLIC_OIDC_CLIENT_ID=agent-builder
# Where /api/* goes: Next fixes its rewrites at build time.
ARG GATEWAY_URL=http://gateway:8480
ENV NEXT_PUBLIC_OIDC_AUTHORITY=$NEXT_PUBLIC_OIDC_AUTHORITY \
    NEXT_PUBLIC_OIDC_CLIENT_ID=$NEXT_PUBLIC_OIDC_CLIENT_ID \
    GATEWAY_URL=$GATEWAY_URL
RUN pnpm build

FROM node:24.22.3-alpine@sha256:116b800c3754b440ee0aa3ed2f20f5bf3d99a554bfd9adeea09ea8017f6e85f5
ENV NODE_ENV=production NEXT_TELEMETRY_DISABLED=1 PORT=3000 HOSTNAME=0.0.0.0
WORKDIR /app
COPY --from=build --chown=node:node /app/.next/standalone ./
COPY --from=build --chown=node:node /app/.next/static ./.next/static
# The fonts' licence (OFL-1.1 asks that it travel with them, ADR 0022), served at /licenses/fonts.txt.
COPY --from=build --chown=node:node /app/public ./public
# node, by number: Kubernetes can only verify a numeric user isn't root (#222).
USER 1000:1000
EXPOSE 3000
CMD ["node", "server.js"]
