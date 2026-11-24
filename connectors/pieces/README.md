# Adopted pieces

Activepieces pieces we run, each **built from source at a pinned commit** ([ADR 0009](../../docs/adr/0009-connector-runtime-and-connections.md) §3, #100). We don't use the npm bundles: they declare no licence, and inline their dependencies, so we couldn't check what they contain.

| File | |
| --- | --- |
| `<piece>/piece.json` | The repository, the full commit SHA, the piece's path, and the repository packages it uses. Reviewed by hand. |
| `<piece>/package.json`, `package-lock.json` | The third-party dependencies, resolved once and installed with `npm ci --ignore-scripts` |
| `<piece>/sbom.cdx.json` | CycloneDX 1.6 SBOM of what the bundle actually contains (from esbuild's metafile), with hashes |
| `<piece>/licenses.json` | Each component's licence, checked against [`licenses.toml`](../../licenses.toml) |
| `<piece>/conformance.json` | Scripted cases: an action, its input, the provider's responses, and what we expect |
| [`../pieces.lock`](../pieces.lock) | Each bundle's SHA-256, which the runtime enforces |

```bash
uv run python scripts/build_pieces.py           # build and verify every piece against the lock
uv run python scripts/build_pieces.py --update  # after changing piece.json: resolve again, rewrite the lock
```

Builds are reproducible: the same commit and lockfile give the same bytes on macOS and Linux. So a hash that differs from the lock fails the build, and the build refuses to "fix" the lock without `--update`. The build also refuses:
- a commit that isn't a full SHA;
- any path in the repository's commercial `ee` directories or its server and web code;
- a repository LICENSE that isn't the MIT licence with that `ee` exception;
- conflicting dependency versions;
- a bundled component whose licence is outside the policy.

Adopted so far: `resend`, `gmail`, `slack`, `github`, `google_calendar`, `google_sheets`, `notion` and `linear`, all from the same commit.

## Adopting a piece

1. Read the piece's source at the commit you pin, especially its HTTP calls (hosts, paths built from input) and what it does with `context`.
2. Add `piece.json`, then run `scripts/build_pieces.py --update <piece>`. Review the lockfile, the SBOM and the licence report.
3. Add the catalog entry in [`../catalog/`](../catalog/), starting from a draft (`uv run python scripts/catalog_draft.py piece <name>`, see [`../drafts/`](../drafts/)): our action names, each with the piece action as its `binding`, closed and bounded input schemas, `writes`, `requires_approval` and the connector's `egress` hosts. Use the piece's `classification` and `aiMetadata.idempotent` as a starting point, not as the answer. Watch for inputs the piece puts into URL paths unencoded, like Resend's `email_id`, and constrain them with a `pattern`.
4. Add conformance cases for every catalog action: a success case whose output matches the catalog's output schema, plus the error cases that matter (401, 429, a 4xx). `scripts/test_pieces.py` runs them and checks:
   - every binding exists in the bundle;
   - the piece's required props are required by the catalog;
   - the catalog takes no input the piece doesn't;
   - the requests sent match what's expected;
   - the credential never appears in a result.

   A case can check the output with JSON Pointers (`"output": {"/results/count": 2}`), a `retry_after`, and, for Gmail's `raw` messages, the MIME headers and text (`"mime": {...}`). The expected `code` is the one the worker reports, after the entry's `errors`.
5. Optionally, run the live canaries ([`scripts/test_canary.py`](../../scripts/test_canary.py)) with test accounts: the same actions against the real API, checked against the catalog's output schemas.
