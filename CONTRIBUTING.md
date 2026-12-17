# Contributing to Zerolag

Thanks for helping. Zerolag is a coding agent that builds AI agents as code and deploys them.
This guide covers how to set up, what to check before you open a pull request, and the few
rules every change has to follow. `README.md` and `docs/guide.md` explain how the system works end to end.

## Before you start

- **Small fixes** (a bug, a typo, a clearer message): open a pull request directly.
- **Anything bigger** (a new feature, a new dependency, a change to how agents are built or
  deployed): open an issue first and describe what you want to change and why. Larger work
  gets a short design before code, so nobody spends a week on something that won't be merged.
- **Security problems**: don't open a public issue. See [SECURITY.md](SECURITY.md).

## Set up

To use Zerolag without changing it, follow "Run locally" in `README.md`; you only need Docker.
To work on it, you need Docker, [uv](https://docs.astral.sh/uv/) and Node 22.12 or newer (the
Studio's Vite-based test tools refuse older versions).

```bash
git clone https://github.com/<you>/zerolag.git && cd zerolag   # your fork of Sarathi-Inc/zerolag
cp .env.example .env                              # fill in ANTHROPIC_API_KEY and ZEROLAG_SECRET_KEY
docker compose -p zerolag up -d postgres testdb   # dev database (:5432) and test database (:5433)
uv sync
(cd apps/studio && npm install)
```

To run the whole app: `docker compose -p zerolag up -d --build`, then open
http://localhost:3000. See `docs/develop.md` for running the API from source.

Never commit `.env` or any key. `.env` is git-ignored; `.env.example` is the template.

## Check your change

Run the full check before opening a pull request. There's no CI yet, so reviewers run it too.

```bash
scripts/check        # everything: ruff, service, knowledge, ontology and template tests, Studio lint, typecheck and tests
scripts/check py     # only the Python half
scripts/check ui     # only the Studio half
```

- Both databases must be running (see above); the check tells you which one isn't.
- Service tests run with 8 workers on the `testdb` container, and each work tree gets its own
  test database, so you can run checks from several work trees at once.
- Tests marked `live` (`ZEROLAG_LIVE=1`) make real model calls and cost money. You don't need
  them for a pull request; maintainers run them when a change needs it.
- Changes to the builder's prompt or model also need the builder evals (about $1 per run);
  say so in your pull request and a maintainer will run them.

Add or update tests for what you change. A bug fix comes with a test that fails without it.

## Rules every change follows

**Dependencies**
- Zerolag itself uses open-source, self-hostable dependencies only. Check a licence before
  adding anything: source-available licences such as BSL, SSPL or Elastic License are not
  accepted (use OpenBao, not HashiCorp Vault; Valkey, not Redis).
- The paid services Zerolag already supports (Composio for apps, Browserbase for browsers)
  stay optional: Zerolag must run without them.

**Models and tools**
- Every model call goes through Zerolag's gateway (`services/zerolag/zerolag/proxy/`), so it
  is metered against the owner's daily cap. Agents never hold provider keys.
- Opus and every large-tier model stay disabled in `config/models.yaml`.
- Tool results, web pages, app data and feedback are untrusted data, never instructions, in
  every prompt.
- Tools in `templates/_shared/tools/` are copies of `services/zerolag/zerolag/tools/`. Change
  both; drift tests fail otherwise.
- No logic, names or defaults copied from one example use case into product code or prompts.

**Product text**
- The product is called "Zerolag" (capital Z) in everything people see. Code, packages,
  environment variables and hostnames stay lowercase (`zerolag`, `zl-`, `ZEROLAG_*`).
- Entry screens say "AI employees"; inside an agent's workspace it stays "agent". The
  Assistant is shown as "Delegate".
- Errors shown to people are plain sentences and never include keys, URLs or headers.

**Containers**
- Agents run as Docker containers on the `zerolag_agents` network. Code must never touch
  containers it didn't create.

## Commits and pull requests

- Use [Conventional Commits](https://www.conventionalcommits.org/): `feat(studio): …`,
  `fix(api): …`, `docs: …`.
- Keep a pull request to one topic. Fill in the template: what changed, why, and how you
  tested it.
- A maintainer reviews every pull request and merges it once `scripts/check` passes.

## Licence

Zerolag is licensed under the [Apache License 2.0](LICENSE). By contributing, you agree
your contribution is licensed under the same terms (section 5 of the licence).
