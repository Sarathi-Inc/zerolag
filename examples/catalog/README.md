# Example connector catalog

Catalog entries for the placeholder connectors the [example specs](../) use: `billing`, `crm`, `helpdesk` and `example_mail`. They have `kind: fake`, so they only ever run against fake executors in tests and are never published.

Real, reviewed connectors live in [`connectors/catalog/`](../../connectors/catalog/). The format is described there.

```bash
uv run agent-spec validate --strict --catalog connectors/catalog --catalog examples/catalog examples/*.yaml
```
