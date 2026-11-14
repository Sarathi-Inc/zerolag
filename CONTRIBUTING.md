# Contributing to Agent Builder

Thanks for your interest in contributing. This project is at an early stage, so design discussion is as valuable as code.

## Ground rules

- Be respectful. All participation is covered by our [Code of Conduct](CODE_OF_CONDUCT.md).
- The [technical guide](docs/architecture/technical-guide-v2.1.md) describes the intended architecture. If a change departs from it, open an issue or an [ADR](docs/adr/) first.
- Never commit secrets, credentials, real customer data or production tokens, including in test fixtures.
- Report security vulnerabilities privately, as described in [SECURITY.md](SECURITY.md).

## Development setup

Requirements: Python 3.12+ and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/Sarathi-Inc/agent-builder.git
cd agent-builder
uv sync
uv run pytest
```

Before opening a pull request:

```bash
uv run ruff check .
uv run ruff format --check .
uv run pytest
uv run python scripts/check_licenses.py
```

### Dependencies

Every dependency must be open source and self-hostable ([ADR 0006](docs/adr/0006-open-source-dependencies.md)). CI checks the licence of every locked Python package against [`licenses.toml`](licenses.toml). If a package's metadata doesn't state its licence, add an `[overrides]` entry with the licence you verified in its LICENSE file. Allowing a new licence, or making an exception, needs an ADR.

## Workflow

1. For anything beyond a small fix, open or comment on an issue first so the approach can be agreed.
2. Fork the repository and create a branch from `main`.
3. Keep each pull request focused on one change, and add or update tests.
4. Write clear commit messages in the imperative mood, for example `Add structural validation for node edges`.
5. Open the pull request and fill in the template. CI must pass before review.

## Architecture Decision Records

Significant or hard-to-reverse decisions are recorded in [`docs/adr/`](docs/adr/). Examples include a new dependency in the runtime path, a change to the spec schema, or a change to a security boundary. Copy [`0000-template.md`](docs/adr/0000-template.md), take the next number, and open it as a pull request.

## Developer Certificate of Origin

By contributing, you certify that you wrote the contribution or otherwise have the right to submit it under the project's license ([DCO 1.1](https://developercertificate.org/)). Sign off each commit:

```bash
git commit -s -m "Your message"
```

## License

Contributions are licensed under the [Apache License 2.0](LICENSE).
