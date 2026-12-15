# Faster checks: test suite and evals

Approved by the owner 2026-12-15. A small change: test and eval tooling only.

## Why

A backend feature takes 2–3 h, and about 60% of the implementer agents' time is running
`scripts/check` or waiting for it (measured from the Level 8 plan 2–3 session transcripts). The
service test suite takes **13 min 42 s** one test at a time and runs 6–10 times per feature. The
loop evals run their cases one at a time (about 10–15 min a run).

## Goals, non-goals, anti-goals

- **Goal:** `scripts/check py`'s service tests in about 3 min, with every test passing as today.
  Loop evals in about the time of their slowest case. Builder evals skip work that can't change.
- **Non-goals:** test selection by diff (pytest-testmon); changes to the knowledge and ontology
  suites (they stay on the dev Postgres; they're small); CI.
- **Anti-goals:** any change to product code, to what a test asserts, or to how an eval scores. A
  test that only passes in parallel, or only alone, is a failure of this work.

## Measured (2026-12-15, 18-core Mac, OrbStack)

| Setup | Service tests |
|---|---|
| Today: one at a time, dev Postgres | 13 min 42 s |
| 8 workers, dev Postgres, cheaper cleanup | 4 min 31 s |
| **8 workers, test Postgres, cheaper cleanup** | **3 min 10 s** (3052 passed) |
| 12 workers, test Postgres | 3 min 36 s (the slowest files set the floor) |
| 16 workers, test Postgres | hung at 98% on one test (hence the timeout) |
| One at a time, test Postgres, cheaper cleanup | 11 min 51 s |
| **After the change** (`scripts/check py`, 2 runs) | **3 min 14 s, 3 min 25 s** (3076 passed) |

After the change the template tests (about 7 min, unchanged) are the largest step of
`scripts/check py` (about 11 min in all).

The dev Postgres runs with defaults (100 connections, 32 taken by the stack; 64 locks per
transaction): 8 workers hit connection timeouts once, 12 ran out of lock memory once. Emptying all 42
tables before each test costs about 185 ms; checking which tables have rows costs under 1 ms.

## Approaches

1. **Chosen: parallel workers on a separate tuned test Postgres, cheaper cleanup, a timeout.**
2. Raise the dev Postgres limits instead: needs a restart of the dev database, still competes with the
   running stack and other sessions' tests. Rejected.
3. Run only the tests a diff touches (testmon): risks skipping a test that matters, and the parallel
   run already gets most of the gain. Rejected for now.

## Design

1. **Test Postgres.** A `testdb` service in `docker-compose.yml`: `pgvector/pgvector:pg17`, port
   `127.0.0.1:5433:5432`, data on tmpfs, `max_connections=400`, `max_locks_per_transaction=512`,
   `fsync=off`, `synchronous_commit=off`, `full_page_writes=off`, `shared_buffers=1GB`. Safe only
   because its data is thrown away. The dev `postgres` service is unchanged
   (`test_compose.py` pins its port).
2. **Parallel tests.** `pytest-xdist` (MIT) as a dev dependency. `scripts/check` runs the service
   tests with `-n 8 --dist loadfile`: each file stays on one worker, so the per-file side databases
   (`DBOS_DB`, `MIGRATE_DB`, `zerolag_eval_reset_test`) never collide. `conftest.py` picks
   `zerolag_test_<worker>` when `PYTEST_XDIST_WORKER` is set, from the same base URL
   (`ZEROLAG_TEST_DATABASE_URL`).
3. **Worker databases.** Created when missing (with the `vector` extension) by a session fixture or
   by `scripts/check`, so a fresh `testdb` needs no manual step.
4. **Cheaper cleanup.** `_truncate` empties only tables that have rows, plus tables that own a
   sequence (so `RESTART IDENTITY` still resets every counter). The state each test starts from is
   the same as today.
5. **Timeout.** `pytest-timeout` (MIT) with a per-test limit generous enough for today's slowest
   test (about 55 s under load); a stuck test fails with its stack instead of hanging the run.
6. **`scripts/check`.** Starts or expects `testdb`, points the service tests at port 5433, runs
   them in parallel. Plain `uv run pytest` keeps working as today (dev Postgres, one at a time).
7. **Loop evals.** `python -m zerolag.evals.loop --concurrency N` (default 4) runs cases at once;
   each case already has its own owner and agent. Per-case spend limits and scoring are unchanged.
8. **Builder evals.** `--rerun-failed` runs only the cases that failed in the latest results JSON.
   A result cache keyed by a hash of the rendered builder prompt, the model id and the case skips
   a case whose last result with the same key passed; `--no-cache` runs everything. The cache lives
   with the git-ignored results.

## Left to the builder

- Exact timeout value, and whether worker databases are made by a fixture or by `scripts/check`.
- Which inputs exactly make up the builder-eval cache key (anything that changes what the model
  sees must be in it: prompt, tool list, capability text, model, case).
- Recording the new timings in the plan's final step.
