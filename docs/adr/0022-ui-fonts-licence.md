# 0022. The builder UI's fonts: OFL-1.1

- Status: accepted
- Date: 2026-11-26

## Context

The Studio look for the builder UI (`docs/superpowers/specs/2026-11-26-ui-studio-design.md`) sets page titles in Source Serif 4 and everything else in Inter. The project rule is open source and self-hosted only, so the fonts come from npm packages and are bundled into the UI at build time; no browser ever calls a font service.

`scripts/check_ui_licenses.py` refuses both packages:

| Package | Licence | What it is |
| --- | --- | --- |
| `@fontsource-variable/inter` 5.3.0 | OFL-1.1 | The Inter variable font files, and the CSS that declares them |
| `@fontsource-variable/source-serif-4` 5.3.1 | OFL-1.1 | The Source Serif 4 variable font files, and the CSS that declares them |

The policy says adding a licence to `allowed`, or a package to the exceptions, needs an ADR. (The third new package, `lucide-react`, is ISC and already allowed.)

## Decision

1. **Two named exceptions, not `OFL-1.1` in `allowed`.** The SIL Open Font License is an open licence (OSI-approved, and the FSF calls it free) written for fonts. It allows bundling and redistributing the fonts with any software, commercial or not. The two packages are listed under `[npm-exceptions]` by name and licence, so a change of licence, or a new OFL package, fails the check again until it has a reason of its own.
2. **The fonts are redistributed as Fontsource publishes them, with no further changes.** Fontsource converts them to WOFF2 and splits them by character range, which the OFL's FAQ counts as modification. The OFL allows that, under the fonts' original names, except for a Reserved Font Name: Source Serif 4 reserves "Source". So we never subset, convert or rename them ourselves. If we ever did, the result would need a new name without "Source". The fonts are never sold on their own.
3. **The licence travels with the fonts.** The image serves the full OFL text with each font's copyright at `/licenses/fonts.txt` (`apps/builder-ui/public/licenses/fonts.txt`, copied from the packages), and `NOTICE` names both fonts.

**Update (the sign-in theme):** Keycloak's sign-in pages use the same two fonts, from a CSS-only login theme (`deploy/keycloak-themes/studio`). It carries three of Fontsource's WOFF2 files, byte for byte (Inter in Latin and Latin Extended, Source Serif 4 in Latin), with the same licence text beside them (`login/resources/fonts/LICENSE.txt`). Keycloak serves them; no browser calls a font service there either.

## Consequences

- The UI's licence check passes again.
- Updating either font package means regenerating `public/licenses/fonts.txt` from the new package's `LICENSE`, and copying the new WOFF2 files and licence into the sign-in theme (and the chart's copy, which a test compares).
- Any other font package still needs its own entry, and this ADR or a new one as its reason.
