# Agents inside Zerolag, plan 1: follow-ups for plans 2 and 3

Deferred findings from plan 1's task reviews and final review (2026-12-22), triaged LATER by the final review. Plan 2 and plan 3 pick these up.

## Deferred items

- Task 6: minor (deferred): cache thrash on redeploy race (5); stopped/deleted agents keep cached app until LRU (6); preview-scope router test (7) -> add in Task 8.
- Task 6: ⚠️ confirm agent app runs model work inline (no background work escaping ceiling) — asked in fix round 1.
- Task 6: minor (deferred): router log.exception may record DB URLs etc. in server logs; exceptions after response start now logged and swallowed.
- Task 7: minor (deferred): on_conflict_do_nothing shortfall not logged; tar member name not compared; peak memory of large history copy; task→chat switch leaves tasks.db on volume (plan 2).
- Task 7: minor (deferred, PRIORITY for final review): volume read doesn't compare volume owner/project labels with the deploying agent (tenancy check; unreachable today).
- Task 7: minor (deferred): retried deploy after container loss reads volume insert-only (before_switch keyed on has_deployed_rows); old token unrevoked if process dies between switch and _retire or revoke fails; retried volume copy labels runs with native build; volume read via image even when stopped container exists.
- Task 8: minor (deferred): late rows after session end survive till restart; leak test should assert no preview rows in env=deployed; stranger-404 test counts rows not agent requests; startup cleanup try blocks linked; linear scan of live sessions.
- Task 8: ⚠️ for final review — startup deletes every preview row: confirm Coolify stops the old API before the new one starts (no overlapping replicas).
- Task 9: minor (deferred): vacuous temp-dir assertion in test_revoke_failure...; half-entered lifespan on cancel during __aenter__ (runner); unexplained /health route in native app; release check silently skips deployed agent without AgentVersion; unlisted run_saved errors stop the release check; release check can overlap API-side saved run (CLAUDE.md note).
- Task 10: minor (deferred): project-deploy.tsx Stop button indentation; stale "standalone/downloaded/run on their own" comments (generate/templates.py:27,112; knowledge/tool.py:3; tools/skills_local.py:2; studio lib/roster.ts:36); templates.py "knowledge": False comment; guide.md trailing newline.

## Final review recommendations

- Plan 2: task SSE and A2A streaming can't use httpx ASGITransport (it buffers); serve directly or via a streaming ASGI bridge.
- Plan 2: graceful shutdown (uvicorn --timeout-graceful-shutdown plus stop_grace_period) so in-flight native runs finish and are recorded; DB pool sizing for 50 concurrent agent runs plus the Studio.
- Plan 3: bulk migration reuses legacy._import but streams rows, reports per agent; readers move to direct table reads; feedback sync goes; template skeletons, vendored tools and drift tests go.
- docs/deploy-coolify.md: no replicas or rolling updates (startup sweeps preview and check rows).
