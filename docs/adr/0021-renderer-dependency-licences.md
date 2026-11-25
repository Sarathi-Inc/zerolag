# 0021. The renderer's dependency licences

- Status: accepted
- Date: 2026-11-25

## Context

The renderer (ADR 0019 §6, #246) turns a reviewed HTML template and a run's data into a PDF with WeasyPrint (BSD-3-Clause). It runs as its own service, in its own image (`deploy/renderer`), with no network. `scripts/check_licenses.py` checks every installed Python package against `licenses.toml` (ADR 0006). Every new package passes except two that WeasyPrint requires:

| Package | Licence | What it is |
| --- | --- | --- |
| `pillow` 13.0.0 | MIT-CMU | Image decoding, for images embedded in templates |
| `pyphen` 0.18.1 | GPL-2.0-or-later, LGPL-2.1-or-later or MPL-1.1, at the user's choice; it also bundles 84 hyphenation dictionaries, each under its own licence | Hyphenation |

The policy says adding a licence to `allowed`, or a package to the exceptions, needs an ADR.

## Decision

1. **Allow `MIT-CMU`.** This is the historical Python Imaging Library licence (SPDX `MIT-CMU`, OSI-approved as HPND). It is a permissive notice-only licence, no stronger than MIT, which is already allowed.
2. **One named exception: `pyphen`, used under MPL-1.1, its code only.**
   - Of its three licences, MPL-1.1 is a file-level weak copyleft, as MPL-2.0 is, and MPL-2.0 is already allowed. We don't modify Pyphen. The only obligation is that its source stays available, which it does, unmodified on PyPI.
   - **No dictionaries are shipped.** The renderer's image deletes `pyphen/dictionaries`, so none of their separate licences apply. Without them WeasyPrint doesn't hyphenate (`hyphens: auto` has no effect). Hyphenation isn't needed for invoices and letters.
   - It's listed under `[exceptions]` by name, citing this ADR.
3. **Both are only in the renderer.** The renderer is a separate process and image. The gateway and worker images don't install `agent-renderer` (the worker talks to the renderer over HTTP with the standard library), so nothing else ships Pillow or Pyphen.

## Consequences

- The licence check passes for the whole workspace, which now includes `agent-renderer`.
- `MIT-CMU` is allowed for any Python dependency from now on. It's as permissive as what's already allowed.
- `NOTICE` names Pyphen and its licence.
- If we ever want hyphenation, the dictionaries' licences need their own review first.
