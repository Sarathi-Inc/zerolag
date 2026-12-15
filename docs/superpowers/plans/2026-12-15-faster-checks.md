# Faster checks Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `scripts/check py`'s service tests in about 3 min instead of 13.7, loop evals in parallel, builder evals that skip work that can't change — with no product-code change and no change to what any test or eval checks.

**Architecture:** A throwaway-data `testdb` Postgres (port 5433) for the service tests; pytest-xdist runs 8 workers, one test file per worker, each on its own database (`zerolag_test_gw<N>`) chosen in `tests/conftest.py`; the per-test cleanup empties only tables that have rows. The eval CLIs get a concurrency option (loop) and a result cache plus re-run of failures (builder).

**Tech Stack:** pytest, pytest-asyncio, pytest-xdist (MIT), pytest-timeout (MIT), SQLAlchemy async, Postgres 17 (pgvector image), Docker Compose, bash.

**Spec:** `docs/superpowers/specs/2026-12-15-faster-checks-design.md`

## Global Constraints

- No change under `services/zerolag/zerolag/` except `zerolag/evals/` (eval tooling). No test assertion changes except new tests.
- New dependencies: `pytest-xdist` and `pytest-timeout` only, in the `dev` dependency group of `services/zerolag/pyproject.toml` (both MIT).
- `testdb`: image `pgvector/pgvector:pg17`, ports `127.0.0.1:5433:5432`, tmpfs data, `max_connections=400`, `max_locks_per_transaction=512`, `fsync=off`, `synchronous_commit=off`, `full_page_writes=off`, `shared_buffers=1GB`. The dev `postgres` service is unchanged.
- `scripts/check` service tests: `-n 8 --dist loadfile --timeout 120` against `postgresql+asyncpg://zerolag:zerolag@localhost:5433/zerolag_test`.
- Plain `uv run pytest` (no xdist) behaves as today: `ZEROLAG_TEST_DATABASE_URL` or the dev Postgres default, database `zerolag_test`.
- Errors printed to people are plain sentences. Conventional Commits with the session's co-author line. Work in `.worktrees/faster-checks`; commit only as the steps say, no push.

## Review Focus

1. A fresh `testdb` (no worker databases, no `vector` extension) — the first `scripts/check` must create them, not fail. Test in Task 2.
2. `testdb` not running — `scripts/check` must stop with a plain sentence naming the start command, not a stack of connection errors. Checked in Task 4.
3. A builder-eval cache hit after the builder code, `config/models.yaml` or the case changed — must miss. Test in Task 6.
4. `--rerun-failed` with no earlier results file for that model — plain message, exit 2. Test in Task 6.
5. A test that writes to a table and leaves it, followed by one that expects it empty, across the new cleanup — must start clean, and the sequence-owning table's ids must restart at 1. Test in Task 3.

---

### Task 1: The test Postgres service

**Files:**
- Modify: `docker-compose.yml` (new `testdb` service)
- Test: `services/zerolag/tests/test_compose.py`

**Interfaces:**
- Produces: a Compose service `testdb` on `127.0.0.1:5433`, user/password `zerolag`, database `zerolag_test`; started with `docker compose -p zerolag up -d testdb`.

- [ ] **Step 1: Write the failing tests** in `test_compose.py`:

```python
def test_testdb_listens_on_this_machine_only():
    assert compose()["services"]["testdb"]["ports"] == ["127.0.0.1:5433:5432"]

def test_testdb_keeps_nothing_and_skips_disk_syncs():
    svc = compose()["services"]["testdb"]
    cmd = " ".join(svc["command"])
    for flag in ("fsync=off", "synchronous_commit=off", "full_page_writes=off",
                 "max_connections=400", "max_locks_per_transaction=512", "shared_buffers=1GB"):
        assert flag in cmd
    assert "volumes" not in svc            # data lives on tmpfs only
    assert svc["tmpfs"] == ["/var/lib/postgresql/data:size=4g"]
    assert svc["environment"]["POSTGRES_DB"] == "zerolag_test"
```

- [ ] **Step 2: Run** `cd services/zerolag && uv run pytest tests/test_compose.py -q` — Expected: the two new tests FAIL (KeyError `testdb`).
- [ ] **Step 3: Add the `testdb` service** with the Global Constraints values, `command` as a list (`["postgres", "-c", "fsync=off", …]`), `shm_size: 1g`, a `pg_isready` healthcheck like the `postgres` service's, a comment saying its data is thrown away on every restart and it serves only tests. No other service depends on it.
- [ ] **Step 4: Run** the same tests — PASS. Then `docker compose -p zerolag up -d testdb` and `docker compose -p zerolag exec testdb pg_isready -U zerolag` — "accepting connections". (If a hand-made `zerolag-testdb` container from the measurements is running on 5433, `docker rm -f zerolag-testdb` first; it is not another project's.)
- [ ] **Step 5: Commit** `feat(tests): a throwaway test Postgres on port 5433`

### Task 2: One database per worker, created when missing

**Files:**
- Modify: `services/zerolag/tests/conftest.py` (`TEST_DB_URL`, `_schema`)
- Modify: `services/zerolag/pyproject.toml` (dev group: `pytest-xdist`, `pytest-timeout`); `uv.lock`
- Test: `services/zerolag/tests/test_test_databases.py`

**Interfaces:**
- Produces in `conftest.py`:
  - `def worker_db_url(base: str, worker: str | None) -> str` — `base` unchanged when `worker` is None; otherwise the same URL with database `f"{base_db}_{worker}"` (e.g. `zerolag_test` + `gw3` → `zerolag_test_gw3`).
  - `TEST_DB_URL = worker_db_url(os.environ.get("ZEROLAG_TEST_DATABASE_URL", <today's default>), os.environ.get("PYTEST_XDIST_WORKER"))` — other test modules keep `from conftest import TEST_DB_URL`.
  - `async def ensure_database(url: str) -> None` — connects to the `postgres` database of the same server with `isolation_level="AUTOCOMMIT"`, creates the database if missing, then `CREATE EXTENSION IF NOT EXISTS vector` in it.
- `_schema` awaits `ensure_database(TEST_DB_URL)` before its `drop_all`/`create_all`.

- [ ] **Step 1: Write the failing tests:**

```python
def test_no_worker_keeps_the_url():
    assert worker_db_url("postgresql+asyncpg://u:p@h:5433/zerolag_test", None) == \
        "postgresql+asyncpg://u:p@h:5433/zerolag_test"

def test_a_worker_gets_its_own_database():
    assert worker_db_url("postgresql+asyncpg://u:p@h:5433/zerolag_test", "gw3") == \
        "postgresql+asyncpg://u:p@h:5433/zerolag_test_gw3"

async def test_ensure_database_creates_a_missing_one_with_vector():
    url = make_url(TEST_DB_URL).set(database="zerolag_test_ensure_probe")
    # drop it first through an AUTOCOMMIT admin engine, then:
    await ensure_database(url.render_as_string(hide_password=False))
    await ensure_database(url.render_as_string(hide_password=False))  # second call is a no-op
    # assert: pg_database has it, and pg_extension in it has 'vector'; then drop it
```

- [ ] **Step 2: Run** `uv run pytest tests/test_test_databases.py -q` — FAIL (ImportError).
- [ ] **Step 3: Implement** `worker_db_url` (via `sqlalchemy.engine.make_url(...).set(database=...)`, rendered with `hide_password=False`), `ensure_database`, the new `TEST_DB_URL` line and the `_schema` call. `uv add --group dev pytest-xdist pytest-timeout`.
- [ ] **Step 4: Run** the new tests — PASS. Then, with `testdb` up and no worker databases in it:
  `ZEROLAG_TEST_DATABASE_URL=postgresql+asyncpg://zerolag:zerolag@localhost:5433/zerolag_test uv run pytest -q -n 8 --dist loadfile` — Expected: `3052+ passed`, 0 failed, 0 errors (worker databases were created on the fly). And `uv run pytest -q tests/test_compose.py` with no env var still passes against the dev Postgres.
- [ ] **Step 5: Commit** `test: one test database per xdist worker, created when missing`

### Task 3: Empty only the tables a test wrote to

**Files:**
- Modify: `services/zerolag/tests/conftest.py` (`_truncate`)
- Test: `services/zerolag/tests/test_test_databases.py`

**Interfaces:**
- Produces in `conftest.py`: `async def tables_to_empty(conn: AsyncConnection) -> list[str]` — quoted names of the `Base.metadata.sorted_tables` that have at least one row (one `SELECT EXISTS(...), EXISTS(...), …` round trip), plus every table that owns a sequence (from `pg_depend` joined to `pg_class` with `relkind = 'S'`, `deptype IN ('a','i')`; today that's `build_files`), in `sorted_tables` order.
- `_truncate` runs `TRUNCATE <those> RESTART IDENTITY CASCADE` only when the list is non-empty.

- [ ] **Step 1: Write the failing tests** (these run in order within one file, so they see each other's leftovers):

```python
async def test_empty_tables_are_left_alone(_engine):
    async with _engine.begin() as conn:
        assert await tables_to_empty(conn) == ['"build_files"']

async def test_a_written_table_is_emptied_1_leave_a_user(_engine):
    # insert one users row through the ORM and leave it
async def test_a_written_table_is_emptied_2_it_is_gone(_engine):
    # assert SELECT count(*) FROM users == 0

async def test_sequence_restarts_1_insert_build_files(...):
    # insert a build_files row (and the parents its FK needs) and leave it
async def test_sequence_restarts_2_ids_start_at_1(...):
    # insert again; assert the new build_files id == 1
```

- [ ] **Step 2: Run** `uv run pytest tests/test_test_databases.py -q` — the first test FAILS (ImportError).
- [ ] **Step 3: Implement** `tables_to_empty` and the new `_truncate` body.
- [ ] **Step 4: Run** the file — PASS. Then the full suite both ways: serial on the dev Postgres (`uv run pytest -q`) and parallel on `testdb` (Task 2's command). Expected: both all passed, 0 errors.
- [ ] **Step 5: Commit** `test: empty only the tables a test wrote to`

### Task 4: `scripts/check` uses the fast path

**Files:**
- Modify: `scripts/check` (`service_tests`, `py`)
- Modify: `CLAUDE.md` ("Run" and "Check before merging"), `.env.example` only if it documents test URLs

**Interfaces:**
- Consumes: Task 1's `testdb`, Task 2's worker databases, the pytest flags from Global Constraints.

- [ ] **Step 1: Change `py()`**: after the dev-Postgres check, check `pg_isready -h localhost -p 5433`; if not ready, print `The test database isn't running: docker compose -p zerolag up -d testdb` and exit 1 (the knowledge and ontology suites still need the dev Postgres, so keep that check).
- [ ] **Step 2: Change `service_tests()`** to
  `ZEROLAG_TEST_DATABASE_URL=postgresql+asyncpg://zerolag:zerolag@localhost:5433/zerolag_test uv run pytest -q -n 8 --dist loadfile --timeout 120`. A comment says why `loadfile` (side databases are named per file) and why 8 (12 and 16 were slower or hung in the 2026-12-15 measurements).
- [ ] **Step 3: Verify the guard**: `docker compose -p zerolag stop testdb; scripts/check py` — Expected: the one sentence above, exit 1. Then `up -d testdb`.
- [ ] **Step 4: Verify the speed**: `time scripts/check py` twice. Expected: `check passed` both times; service tests about 3–4 min (record both times).
- [ ] **Step 5: Update `CLAUDE.md`**: under "Run", service tests use `testdb` on 5433 via `scripts/check` (start it with `docker compose -p zerolag up -d testdb`); plain `uv run pytest` still uses `zerolag_test` on 5432.
- [ ] **Step 6: Commit** `perf(check): service tests in parallel on the test Postgres`

### Task 5: Loop evals run cases at once

**Files:**
- Modify: `services/zerolag/zerolag/evals/loop.py` (`parse_args`, `run`)
- Test: `services/zerolag/tests/test_loop_evals.py`

**Interfaces:**
- Produces: `--concurrency N` (int, default 4, values below 1 act as 1) on `python -m zerolag.evals.loop`; `async def run_cases(cases, one: Callable[[LoopCase], Awaitable[R]], concurrency: int) -> list[R]` in `loop.py` returning results in case order.

- [ ] **Step 1: Write the failing tests:**

```python
def test_concurrency_defaults_to_4():
    assert parse_args([]).concurrency == 4

async def test_run_cases_keeps_case_order_and_limits_concurrency():
    # three fake cases whose `one` sleeps 0.05/0.01/0.03 s and records the max
    # number running at once; with concurrency=2: results in case order, max running == 2
```

- [ ] **Step 2: Run** `uv run pytest tests/test_loop_evals.py -q` — new tests FAIL.
- [ ] **Step 3: Implement** `run_cases` (an `asyncio.Semaphore` around each `one`, `asyncio.gather`), and use it in `run()` in place of the `for case in cases` loop. Chat cases without `ZEROLAG_DOCKER=1` still SKIP without running; PASS/FAIL lines print as each case finishes; the results JSON and the exit code are unchanged. Replace the "one at a time" comment with why it's safe: each case makes its own owner and agent.
- [ ] **Step 4: Run** the test file — PASS. No live run is required (it spends money); the final review decides.
- [ ] **Step 5: Commit** `perf(evals): run loop eval cases at once`

### Task 6: Builder evals re-run failures and skip unchanged passes

**Files:**
- Create: `services/zerolag/zerolag/evals/cache.py`
- Modify: `services/zerolag/zerolag/evals/run.py` (`parse_args`, `run`)
- Test: `services/zerolag/tests/test_eval_cache.py`

**Interfaces:**
- Produces in `cache.py`:
  - `def source_fingerprint(build: bool) -> str` — sha256 over the bytes and relative paths, sorted, of `zerolag/builder/**/*.py`, `zerolag/evals/scoring.py`, `zerolag/tools/**/*.py`, repo `config/models.yaml`, and when `build` is true also `templates/**` and `zerolag/generate/**/*.py`.
  - `def case_key(case: EvalCase, model: str, build: bool, fingerprint: str) -> str` — sha256 of `case.model_dump_json()`, `model`, `build`, `fingerprint`.
  - `def load_passes(path: Path) -> set[str]`, `def save_passes(path: Path, keys: set[str]) -> None` — the file is `RESULTS_DIR / "pass-cache.json"` (git-ignored with the results).
  - `def failed_ids(results_dir: Path, model: str) -> list[str]` — case ids with failures in the newest `*-<slug(model)>.json`; raises `SetupError("No earlier results for <model> to re-run.")` when there is none.
- `run.py`: `--rerun-failed` (narrows the cases to `failed_ids`, combined with `--only` by intersection), `--no-cache` (runs everything and still records passes). A cached case prints `PASS <id> (cached)`, counts as passed with cost 0 in the summary, and is listed in the results JSON with `"cached": true` and no outcome. Passing cases' keys are added to the cache after the run.

- [ ] **Step 1: Write the failing tests:**

```python
def test_key_changes_with_case_model_build_and_fingerprint(): ...  # each of the four changes the key
def test_fingerprint_changes_when_a_builder_file_changes(tmp_path, monkeypatch):
    # point the fingerprint's root at a copy in tmp_path; edit one .py under builder/; assert it differs
def test_fingerprint_ignores_files_outside_its_inputs(tmp_path, monkeypatch): ...
def test_passes_round_trip(tmp_path): ...
def test_failed_ids_reads_the_newest_file_for_the_model(tmp_path): ...
def test_failed_ids_without_results_is_a_plain_error(tmp_path):
    with pytest.raises(SetupError, match="No earlier results for"): failed_ids(tmp_path, "m")
async def test_a_cached_case_is_not_run(monkeypatch, tmp_path):
    # run() with a fake run_case that records calls; a case whose key is in the cache file
    # is not called, prints "PASS <id> (cached)", and the summary counts it as passed
```

- [ ] **Step 2: Run** `uv run pytest tests/test_eval_cache.py -q` — FAIL (ImportError).
- [ ] **Step 3: Implement** `cache.py` and the `run.py` changes. The fingerprint's root is a module constant (`SERVICE_ROOT`) so the test can point it elsewhere.
- [ ] **Step 4: Run** the new tests and `tests/test_eval_driver.py tests/test_eval_scoring.py` — PASS.
- [ ] **Step 5: Update** `CLAUDE.md` "Check before merging": `--rerun-failed` to re-run only failures; passes are cached until the builder code, tools, models config or the case change; `--no-cache` for a clean full run (use it for BASELINE.md entries).
- [ ] **Step 6: Commit** `perf(evals): builder evals re-run failures and skip unchanged passes`

### Task 7: Final check and timings

- [ ] **Step 1:** `scripts/check` (all) — `check passed`.
- [ ] **Step 2:** Append the Task 4 timings to the spec's "Measured" table as an "After the change" row.
- [ ] **Step 3:** Clean up the measurement leftovers: `.worktrees/test-speed-exp` (`git worktree remove --force`), the hand-made `zerolag-testdb` container if still present, and `zerolag_test_gw0`–`gw15` in the dev Postgres (`DROP DATABASE IF EXISTS`). Only these names.
- [ ] **Step 4: Commit** `docs: faster checks timings`
