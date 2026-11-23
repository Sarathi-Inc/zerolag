# 0014. The builder UI's dependency licences

- Status: accepted
- Date: 2026-11-23

## Context

The builder UI (ADR 0013 §7, #167) is a Next.js app, so for the first time the project ships JavaScript dependencies in an image of its own. `scripts/check_ui_licenses.py` checks its production dependencies against the policy in `licenses.toml` (ADR 0006). Of its 26 at first, all but three are already allowed (MIT, Apache-2.0, ISC, BSD-3-Clause):

| Package | Licence | What it is |
| --- | --- | --- |
| `@img/sharp-libvips-*` | LGPL-3.0-or-later | The native image library behind `sharp`, an optional dependency Next uses only to optimize images |
| `tslib` | 0BSD | TypeScript's runtime helpers |
| `caniuse-lite` | CC-BY-4.0 | Browser-support data that Next's build tooling reads |

The policy says adding a licence to `allowed`, or a package to the exceptions, needs an ADR.

## Decision

1. **No `sharp`.** The UI doesn't optimize images (`images.unoptimized` in `next.config.mjs`), so `sharp` isn't installed (`pnpm.ignoredOptionalDependencies`). Nothing LGPL is shipped, and nothing about LGPL changes in the policy.
2. **Allow `0BSD`.** It's the BSD licence with even the attribution requirement removed, and it is OSI-approved. It is more permissive than MIT, which is already allowed.
3. **One named exception: `caniuse-lite`, CC-BY-4.0.** It's data (a table of browser features), not code we call. The only obligation is attribution, which `NOTICE` gives. It is listed under `[npm-exceptions]` by name and licence, so a change of licence fails the check again.

## Consequences

- The UI's licence check passes, and it runs in the UI's CI job.
- `0BSD` is allowed for Python dependencies too. It's at least as permissive as everything already allowed, so this is no new risk.
- A new CC-licensed package is still refused until it gets its own entry and reason.
