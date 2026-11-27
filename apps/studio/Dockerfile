FROM node:22-alpine AS deps
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci

FROM node:22-alpine AS build
WORKDIR /app
ENV NEXT_TELEMETRY_DISABLED=1
# NEXT_PUBLIC_SAMPLE_DELAY is deliberately unset: the prototype streams at its natural pace.
COPY --from=deps /app/node_modules ./node_modules
COPY . .
# next.config.ts bakes the /api/* rewrite target at build time
ARG API_URL=http://localhost:8000
ENV API_URL=$API_URL
RUN npm run build

FROM node:22-alpine AS runtime
WORKDIR /app
ENV NODE_ENV=production NEXT_TELEMETRY_DISABLED=1 PORT=3000 HOSTNAME=0.0.0.0
RUN addgroup -S studio && adduser -S studio -G studio
COPY --from=build --chown=studio:studio /app/.next/standalone ./
COPY --from=build --chown=studio:studio /app/.next/static ./.next/static
COPY --from=build --chown=studio:studio /app/public ./public
USER studio
EXPOSE 3000
CMD ["node", "server.js"]
