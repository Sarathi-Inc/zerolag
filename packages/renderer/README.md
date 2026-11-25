# agent-renderer

The renderer ([ADR 0019 §6](../../docs/adr/0019-files-in-runs.md), #246): a reviewed HTML
template and a run's data as a PDF, with [WeasyPrint](https://weasyprint.org) (BSD-3-Clause).

- The template is the agent version's own (`files.render_pdf`'s `template` must be a
  `const` in the spec), filled with Jinja2 in its sandbox, autoescaped.
- It reaches no network. Its fetcher serves only `data:` URLs, and it runs where nothing
  is reachable: compose's internal `render` network; on Kubernetes, a NetworkPolicy with
  no egress.
- Each render runs in a child process, killed after 30 s; at most 50 pages and 10 MB.
- Workers call it with `RENDERER_URL` and `RENDERER_TOKEN` (`agent_worker.renderer_client`).

Its image is `deploy/renderer/Dockerfile`. Pillow and Pyphen's licences:
[ADR 0021](../../docs/adr/0021-renderer-dependency-licences.md).

**Tests** need WeasyPrint's system libraries (Pango). On macOS with Homebrew:
`DYLD_FALLBACK_LIBRARY_PATH=/opt/homebrew/lib uv run pytest packages/renderer`.
Without them, the tests that render are skipped.
