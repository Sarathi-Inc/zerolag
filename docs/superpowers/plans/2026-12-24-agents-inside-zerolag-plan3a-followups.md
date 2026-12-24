# Agents inside Zerolag, plan 3a: follow-ups for plan 3b

Deferred findings from plan 3a's task reviews and final review (2026-12-24), triaged LATER. Plan 3b picks these up together with the plan 1 and plan 2 follow-ups.

## Deferred items

- Task 1: minor (deferred): no test for started_by SET NULL; no CHECK constraints on kind/status/group/outcome.
- Task 2: minor (deferred): reaches_docker not on DeployTarget Protocol (getattr default False); role-less managed volume counts as deployed (untested); FakeTarget volumes_removed shared by both removals.
- Task 3: minor (deferred): groups B/C outside the per-project deploy lock (copies idempotent); group A counts include live traffic between switch and settle; 409 race path untested.
- Task 4: minor (deferred): duplicated run guard block (_claim_run helper); LocalDocker._remove_orphans counts already-gone containers; preview images (tagged by project id) never tidied → follow-ups.
- Task 5: minor (deferred, final review): _tidy_shared failure skips the per-agent tidy (separate try); preview_volumes error indistinguishable from nothing to tidy; remove_orphans not per-container; tidy MOVE_FIRST check outside the lock (harmless); _main untested.
- Task 6: minor (deferred): Move-all wiring not exercised; loose >=5 disabled assertion; poll retries silently on GET failure; "Tidying…" shown twice; "Tidied" rows not rendered (intended per D3).
- Task 6: minor (deferred): busy guard double-click within one render (pre-existing); test import order.

## Notes for plan 3b

- Plan 3b starts only after `python -m zerolag.agents.migrate` exits 0 in production (nothing left in a container) and Tidy has run.
- Owner redeploys now keep a gone container's sealed key, and don't wait on a stopped task container (deploy._prepare, deploy._drain).
- Preview images tagged by project id were never tidied; 3b removes images wholesale.
