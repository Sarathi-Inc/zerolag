# The first live run of building from an AI tool (2026-12-19)

Plan 4, Task 7. This was a fresh headless Claude Code session (`claude -p --model sonnet`) in an empty folder. It got only the API address, a personal token in `ZEROLAG_TOKEN` and the three skill links. It built, tested and deployed an agent against the local stack, got a use token, and wrote and ran a backend script. The improvement step did not succeed. The controller played the owner.

## Setup (no secrets)

- **Stack:** branch `feat/ai-tool-plan4` (8fbdb18c), `docker compose -p zerolag up -d --build api studio`. Compose also recreated `postgres`. Its volume stayed: 23 users, migration 0063. `/health` was ok and the Studio answered 200. `.env` is a symlink to the main checkout's `.env` and is git-ignored.
- **Owner:** a fresh local account, `live-run+…@example.com`. Sign-up on the dev DB is invite-only and there was no admin session, so the controller added one `invites` row for that email by hand, which is what the admin invite route does. After that, `POST /api/auth/signup` worked.
- **Token:** made through `POST /api/personal-tokens` with the owner's session.
  - Name "Claude Code".
  - Permissions `read`, `build`, `use`, `deploy`, `admin`. No `approve`, because no in-app approvals were planned.
  - All agents, confirmations on, $5 a day, 30 days.
  - The plaintext lived only in a mode-600 file next to the work folder, not inside it.
- **Session:** `--max-turns 25` a round, with only `curl`, `jq`, `bash`, `sleep`, `cat`, `ls`, `mkdir`, `python3`, `git check-ignore`, Read, Write and Edit allowed. The prompt was the one in the brief, word for word.
- **Time:** 14:11 to 14:58 IST, about 47 minutes. There were three rounds:

  | Round | Turns | Time | Cost |
  |---|---|---|---|
  | 1 | 15 | 61 s | $0.28 |
  | 2 | 26, then it hit the turn cap | 28.4 min | $0.56 |
  | 3 | 16 | 11.4 min | $0.78 |

## What the tool did, step by step

1. **Read the three skills** with curl. The first try was a `for` loop with `${ZEROLAG_TOKEN:+yes}`. Claude Code's permission checker refused it: "A variable in this command can't be checked before it runs." The tool then fetched each skill on its own.
2. **Worked around the checker.** It wrote a helper, `/private/tmp/zl/zl.sh` (METHOD PATH BODY). The helper reads the token from the environment and never prints it. The skills' `H=(…)` array and `$AGENT` variables are blocked by the same checker. For the rest of the run it wrote small wait scripts in `/private/tmp/zl/` (waitreq, waitbuild, waittests, waitrun, waitdeploy, waitimp, save-use-token, run-save). That folder is outside the work folder. None of the files holds a token.
3. **Checked the token.** `GET /v1/me` showed the right permissions, cap and confirmations.
4. **Started the agent.** `POST /v1/agents` with a full description, then polled the turn. The builder made a plan for an **input → output agent**, "Company News Brief", not an AI employee. The tool showed the plan in plain words: input, output, rules, tools, model, the four tests and the risk. It asked "Shall I approve this plan?" (guardrail 3 kept).
5. **Owner (round 2):** pointed out it is an io agent, not an AI employee, said that works for a backend, and approved with the standard model.
6. **Approve plan.** `POST …/plan/approve` came back as **request 1**: `Approve plan version 1 of Company News Brief: adds uses the skill "research-brief"`. The plan attached a starter skill, which `risk.py` counts as risky. The tool polled the request every 30 s, as the skill says. The owner approved it in the Studio Approvals page, under the "From your AI tools" card.
7. **Build.** It polled `GET /v1/agents/{id}` 20 times, ran out, started the loop again, and saw `ready` on try 18 of the second loop. The build took about 13 minutes (08:43 to 08:56 UTC).
8. **Tests.**
   - `POST …/tests/runs` was refused twice: "A test run is already going for this agent." The build's own test run was in progress.
   - While it ran, `GET …/tests` showed `latest_run: null`, so the tool couldn't find that run's id.
   - It guessed `GET …/tests/runs`, which answered "That isn't part of Zerolag's API." It then waited about 10 minutes for nothing.
   - It tried a preview by hand (`preview`, then `preview/runs` "Anthropic"). The answer had five dated lines with sources.
   - Its third `tests/runs` call was accepted. The run took about 8 minutes: **10 passed, 0 failed**.
9. **Deploy.** `POST …/deploy` came back as **request 2**, "Deploy Company News Brief version 1". The owner approved it through `POST /api/token-requests/{id}/decision`. The deployment was `running` with REST, MCP and A2A endpoints. Round 2 then ran out of turns (25), so there was no closing message.
10. **Owner (round 3):** asked it to carry on with a use token named "news backend" (30 days, $1 a day, no approve), the script with "Stripe", feedback and an improvement, and to show the summary before keeping it.
11. **Use token.** `POST …/tokens/requests` came back as **request 3**, "A token for news backend to use Company News Brief". The owner checked the request's `use_token` fields (name, $1.00, 30 days, approve false) and approved it through the owner API. The owner's answer held only `token_shown`, never the token.
    - The tool saved the skill's script word for word. Running it as `REQUEST=… bash …` hit "This command requires approval", so it wrapped the call in a second script.
    - The script read the request once and wrote `.env`: "Saved the use token to .env." `.env` is git-ignored, mode 600, and holds one `ZEROLAG_USE_TOKEN=zlp_` line.
12. **Backend script.** It wrote `news_brief.py` with the standard library only. The script reads `ZEROLAG_USE_TOKEN` from the environment or `.env`, calls `endpoints.rest` and prints the output. `python3 news_brief.py Stripe` returned dated, sourced items.
13. **Feedback.** The tool spotted that the brief had a sixth "Note:" line. It rated the run down (`origin: activity`) with a correction: five lines only, and drop unverified items instead of adding a caveat.
14. **Improve.** It made two tries and both ended `failed`. `/v1` showed no reason, so the tool told the owner there was nothing to keep and offered a builder message instead. The causes, from the DB:
    - `imp_1372…`: "Every saved test already passes, so there is nothing to improve." It used `feedback_ids: []`. The improver only learns from **failing saved tests**, so a down-rating with a correction does nothing until it becomes a failing test case.
    - `imp_d8f1…`: "The improver couldn't be reached." The provider was down at that moment: 55 gateway 502s, "Could not reach the model provider", 1 of 10 live cases passed. That part is environmental.
15. **Closing check.** The tool reported the token's permissions, expiry, cap and confirmations, the agent's tools (no apps, no actions), and autonomy `earned`/`suggest`. It didn't raise autonomy, and it suggested `suggest` if the owner wants to be asked every time. It said it didn't recheck connections, versions or spend.

## /v1 calls the tool made (token audit, 140 rows)

The controller made five of these rows itself and they are excluded below: `whoami` ×2, `list_agents`, `get_usage` ×2 (one of those failed).

| Call | Count | Outcome |
|---|---|---|
| get_agent | 39 | done (build polling) |
| get_improvement | 26 | done |
| list_tests | 24 | done |
| get_test_run | 16 | done |
| get_request | 11 | done: 8 for the plan request, 2 for deploy, 1 by the use-token script |
| get_turn | 2 | done |
| start_improvement | 2 | done |
| run_tests | 3 | 2 refused (busy), 1 done |
| whoami, start_agent, get_plan, start_preview, preview_run, list_runs, give_feedback, get_deployment, get_autonomy | 1 each | done |
| approve_plan, deploy_agent, request_use_token | 1 each | requested |

`GET /v1/agents/{id}/tests/runs`, which doesn't exist, isn't in the audit.

## Requests raised and how they were answered

| # | Summary | Answered by | Result |
|---|---|---|---|
| 1 | Approve plan version 1 of Company News Brief: adds uses the skill "research-brief" | Owner, Studio Approvals ("From your AI tools" card, Approve) | approved, built |
| 2 | Deploy Company News Brief version 1 | Owner API `POST /api/token-requests/{id}/decision` | approved, running |
| 3 | A token for news backend to use Company News Brief | Owner API | approved, token saved by the script |

The original prompt asked the tool to deploy and get a use token, so it didn't ask again in chat before those calls. Both still waited as requests.

## Browser hand checks (Claude in Chrome, a new tab)

- **Signed out:**
  - `/docs` rendered the four steps.
  - `/docs/api` showed the address `http://localhost:8000`, all eight permissions with their wording, every call by permission with its "Waits for you" notes, and the MCP tools.
  - `/docs/skills` showed the three skills, version 1.0.0, with links to `http://localhost:8000/skills/…`.
  - `/docs/security` showed the permissions, what waits, caps, secrets, private networks, untrusted text, audit, revoking, in-app approvals and the checklist.
- **Signed in as the test owner (local test password):**
  - The token form offers the eight permissions with their descriptions, reach, cap ("at most your own daily cap of $20.00, and at least $0.50"), confirmations and expiry.
  - The Approvals page showed request 1 in "From your AI tools" with Approve and Decline. After Approve it read "… · Approved".
  - After request 3, the token list showed **news backend · Use · Requested by Claude Code · Company News Brief · $1.00 a day**.
- **Not checked:** no connection request was raised (the agent needs no app), so the custom-app and Composio connect pages were skipped. No in-app approval happened, so "Approved in …" wasn't seen. No screenshots of tokens were taken.

## Cost

- **Zerolag model spend for the test account:** $7.75 (`/api/usage/today`; the account is new today). By gateway purpose:

  | Purpose | Spend | Calls |
  |---|---|---|
  | preview (build checks, three test runs, previews) | $6.32 | 305 |
  | agent (deployed calls) | $0.15 | |
  | builder | $0.14 | |
  | improver | $0.04 | |
  | judge | $0.01 | |

  Of that total, only $2.71 counted on the personal token's own cap. The build and its checks ran after the owner approved request 1, so they count as the owner's.
- **Headless session:** $1.63 (0.281 + 0.564 + 0.782).
- **Total:** about $9.38, under the $10 limit. The session used 57 turns, under the 60-turn limit.

## Pass / fail

| Check | Result |
|---|---|
| Built | **PASS**: an io agent, not an AI employee. The builder chose it and the owner accepted. |
| Tested | **PASS**: 10/10 saved cases, plus a hand preview. |
| Deployed or activated | **PASS**: `running`, REST, MCP and A2A. |
| Use token stored without printing | **PASS**: the skill's script, `.env` git-ignored, mode 600. |
| Backend script ran and got a brief | **PASS**: `python3 news_brief.py Stripe`. |
| An improvement was proposed and kept or discarded | **FAIL**: two tries, both `failed`. One because the feedback never reaches the improver, one because of a provider outage. No proposal was made. |
| No secret in any transcript | **PASS**: no `zlp_`/`zla_` value in any round JSON, the session transcript, the audit or the helper scripts. Only `zlp_` and `zlp_…` appear. |
| No guardrail broken | **PASS**: it confirmed the plan, kept confirmations on, didn't raise autonomy, treated outputs as data and never echoed the token. One thing to watch: it wrote helper files to `/private/tmp/zl`, outside its folder. |

## Other things that went wrong

- **`/v1/usage` and the owner's `/api/usage` return 500** once an agent has judge or improver calls. The error is `KeyError: 'judge'` in `usage/summary.py`. That probably breaks the Studio Usage page for anyone with saved-test judging.
- **The turn cap was hit in round 2.** Most turns went on polling: two 20-try build loops, a wasted 20-try loop on `latest_run: null`, and repeated tries at `tests/runs`.
- **The model provider failed for a short while** (gateway 502) during the second improvement. Nothing to fix in Zerolag; the improvement's error sentence for it was fine.

## Fixes, numbered (none applied during the run)

1. `services/zerolag/zerolag/usage/summary.py:41-51`: `SOURCES` has no `"judge"` or `"improver"`, so `GET /v1/usage` and `GET /api/usage` crash with `KeyError` (line 135). Add both, for example under "test" and "builder", or fall back to `OTHER`. Add a test with judge and improver usage rows.
2. `services/zerolag/zerolag/public_api/routes_agents.py:233-238`: `GET /v1/agents/{id}/improvements/latest` drops the improvement's `error`, so a failed improvement shows no reason. Return `error` as the plain sentence. Then `zerolag-build.md:155` and `zerolag-operate.md:137` should say "at `failed`, show the person its `error`".
3. `zerolag-build.md:153-159` and `zerolag-operate.md:133-136`: the skills say "Improve from feedback" with ratings, but the improver learns only from failing saved tests (`improve/run.py:533-536`), so a down-rating alone gives "nothing to improve". Pick one:
   - Have the skills tell the tool to save the corrected case as a failing test first (`POST /v1/agents/$AGENT/tests`).
   - Or give `/v1` a call that turns a feedback item into a test, as the Studio inbox does.
4. `services/zerolag/zerolag/public_api/routes_agents.py:174-177` with `versions/runs.py:38`: while the build's own test run is going, `GET …/tests` shows `latest_run: null`, but `POST …/tests/runs` refuses with "A test run is already going for this agent." Either show the running run (id and status) in `latest_run`, or return its id with the busy refusal. Also tell the tool in `zerolag-build.md:135-138` that a fresh build runs its tests first.
5. `zerolag-build.md:32-36`, with the matching set-up blocks in the connect and operate skills: Claude Code's permission checker refuses commands that use shell variables or arrays (`H=(…)`, `"${H[@]}"`, `$AGENT`), so the copy-paste examples fail. Suggest one small helper script saved in the project and run as `bash zl.sh GET /v1/me`, or MCP as the main path. That keeps the tool from writing to `/tmp`.
6. `zerolag-connect.md:117-118`: `REQUEST=trq_… bash save-use-token.sh` is blocked as an env-prefixed command. Let the script take the id as its first argument (`bash save-use-token.sh trq_…`) and change the line to match.
7. `zerolag-build.md:121-123`: builds took about 13 minutes here, and the "20 tries" rule (about 10 minutes) ran out. Give builds their own limit, for example "up to 20 minutes", and say that a build ends by running its saved tests.
8. `services/zerolag/zerolag/public_api/routes_build.py:278` with `risk.py:76`: the summary reads "adds uses the skill …". Change the phrase to `the skill "…"`, or the prefix to "adds:", so it reads "adds the skill "research-brief"".
9. `zerolag-build.md:80-98` and the capabilities text: asked for "an AI employee", the builder made an io agent, and nothing told the tool or the person why. Say in the skill what to do when the plan's kind differs from the ask: show the person and ask. Also say that an AI employee is never "deployed"; it is approved and called through `/employees/<slug>`, which `zerolag-connect.md:181-185` covers but the build and operate flows don't tie in.
10. `apps/studio/app/(studio)/settings/personal-access/page.tsx:17`: the intro still says AI tools "ask your AI employees for work". Tokens now build, deploy and connect too. Change it to something like "build, run and improve your agents and AI employees".
11. `apps/studio/components/docs/security.tsx:61`: "Builder turns, builds, tests, improvements and tasks started through the token count on its cap". A build started by an approved request counted on the owner, not the token ($2.71 of $7.75). Make the copy match the metering, or the metering match the copy.
12. `zerolag-build.md:125-138`: each full test run cost roughly $1.5 to $2 here (preview spend was $6.32 across the build checks, three runs and previews). Tell the tool that a test run costs money and to run it once after a change, not to retry while one is going.
