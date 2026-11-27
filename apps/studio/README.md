# Zerolag Agent Studio (UI prototype)

A clickable prototype of the Zerolag Agent Studio web app (Next.js, Tailwind, shadcn/ui). It runs entirely on sample data held in the browser session and makes no calls to the Zerolag API. Screens read data only through `lib/data/*`, so a real API can replace the sample layer later.

## Commands

```bash
npm install
npm run dev          # http://localhost:3000
npm run lint && npm run typecheck
npm test             # vitest: data layer
npm run e2e          # Playwright (desktop, tablet, mobile) on its own dev server at http://localhost:3100
```

The e2e dev server uses port 3100, so it never collides with the dev server or the Docker container on 3000. The full-route sweep writes screenshots to `screens/` (git-ignored).

## Docker

From the repo root: `docker compose up -d --build studio` serves the production build at http://localhost:3000.

See the "Zerolag Agent Studio (UI prototype)" section of the [root README](../../README.md).
