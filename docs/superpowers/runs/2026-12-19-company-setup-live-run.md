# The company setup live run (2026-12-19)

Plan 5, Task 3. A fresh headless Claude Code session (`claude -p --model sonnet`) in an empty folder got only the API address, a personal token in `ZEROLAG_TOKEN` and the four skill links. It followed `zerolag-company-setup`: it interviewed the owner, proposed a roster of three as a table, got a yes, and then built and switched on the three helpers one at a time. It asked for the app connections, tested and deployed the one agent that needs no app, and ended with a checklist for the whole firm. The controller played the firm's owner. No Zerolag code was changed during the run.

## Setup (no secrets)

- **Stack:** branch `feat/ai-tool-plan5` (8d85344b), `docker compose -p zerolag up -d --build api studio`. As in plan 4, compose also recreated `postgres`. Its volume stayed: 24 users before and after, migration 0064. `/health` was ok and the Studio answered 200. `.env` is a symlink to the main checkout's `.env` and is git-ignored.
- **Owner:** a fresh local account, `company-run+…@example.com`. Sign-up is invite-only, so the controller added one `invites` row for that email, then used `POST /api/auth/signup`. The row was deleted at the end.
- **Token:** made through `POST /api/personal-tokens` with the owner's session.
  - Name "Claude Code".
  - Permissions `read`, `build`, `deploy`, `use`, `admin`.
  - All agents, confirmations on, $10 a day, 30 days.
  - The plaintext lived only in a mode-600 file outside the work folder.
- **Composio** is configured locally. The owner chose not to sign in to any real Google account: every connection request stayed `pending` ("I'll connect Gmail, Drive and Sheets later").
- **Session:** `--max-turns 25` a round. Allowed: `curl`, `jq`, `bash`, `sleep`, `cat`, `ls`, `mkdir`, `python3`, `git check-ignore`, Read, Write and Edit. The work folder had `git init` and a `.gitignore` with `.env` and `token.env`. The first prompt was the one in the brief, word for word, followed by the four skill links.
- **Time:** 21:48 to 22:07 IST, about 18 minutes over 12 rounds. The session itself was active for 11 minutes; one round (the Website Helper build) took 5.4 minutes. No round hit the turn cap.

## The interview

The tool read the four skills, saved `zl.sh` and `zl-wait.sh` in the work folder, and checked `/v1/me`, `/v1/connections`, `/v1/agents` and `/v1/requests` before asking anything. It then asked one question at a time:

| # | Question (short) | Owner's answer |
|---|---|---|
| 1 | Which tools does the firm use every day (email, drive, chat, practice software), and what is the website built on? | Gmail and Google Drive, no practice software; a simple site that can take a chat widget or call an API. |
| 2 | Where do the documents go once they arrive, and is there a list of what each client owes? | The assistant files attachments into a Drive folder per client; each client has a Google Sheet of needed documents. |
| 3 | What must a person approve before it goes out, and who approves? (It suggested: every client email and every Sheet change.) | Any email to a client and anything about fees; the partner approves; Sheet changes can wait too. |

It then repeated back what it heard in six bullets and proposed the roster. It did not ask about the roles or who would use each helper. It assumed "the partner and the team", and the owner corrected that (round 5).

## The roster

First proposal (round 4), then redrawn with the owner's roles (round 5):

| Name | Kind | What it does | Apps | Waits for approval | Used by |
|---|---|---|---|---|---|
| Document Desk | AI employee | On new client email: saves attachments to the client's Drive folder, ticks the Sheet, finds what is missing and drafts chasers. | Gmail, Drive, Sheets | Every email sent and every Sheet change, to the partner | The accountant, in Zerolag |
| Weekly Status | AI employee | Weekly: reads each client's Sheet and folder and drafts a status note. | Gmail, Drive, Sheets | Every email sent, to the partner | The accountant, in Zerolag |
| Website Helper | Chat agent | Answers common questions from the FAQ documents, with citations; never quotes fees. | None | Nothing (sends no email) | Website visitors; the assistant looks after its FAQ |

It said why the two employees are two rows rather than a team ("never pass work between them"), noted the cost of each build and test run against the $10 cap, and asked "Shall I build this roster, in this order?". The owner said yes in round 6. No team was proposed, so there were no members to reuse or duplicate.

## Each agent

| Agent | Plan shown and confirmed | Requests | Tests | Live |
|---|---|---|---|---|
| Document Desk (AI employee) | Yes. Rules, apps, triggers, model (Sonnet 5.5) and 4 test cases were shown, then "Shall I approve this plan?". | Put live (approved by the owner); Gmail, Drive and Sheets (left pending) | Not run by the tool: it waits for the connections. Zerolag's background test writer ran on its own (see Cost). | On (`ready`); can't act until the apps are connected |
| Weekly Status (AI employee) | Yes for version 1. The owner's yes came with "Monday 08:00 London is fine". The tool then sent that to the builder and approved version 2 without showing it again. The change was exactly the one asked for. | Put live v2 (approved); Gmail, Drive and Sheets (pending, a second set) | Not run (waits for the connections) | On (`ready`) |
| Website Helper (chat) | Yes. The plan showed the topics, rules, no apps, Haiku 5.5 and 5 cases; the owner confirmed Haiku. | Approve plan (it adds the skill "answer-from-documents"; approved); deploy (approved) | Run once: **8 of 11 passed**. The 3 failures were document questions with no FAQ uploaded yet, as the tool predicted. It didn't retry. | `running`, REST, MCP and A2A; container `zl-deployed-website-helper` |

No use token was asked for, because the owner said the website comes later.

## Requests and answers

| Request | Answered | Result |
|---|---|---|
| Put plan version 1 of Document Desk live | Owner API `POST /api/token-requests/{id}/decision` | approved, `ready` |
| Connect Gmail / Google Drive / Google Sheets for Document Desk (3) | not answered | pending |
| Put plan version 2 of Weekly Status live | Owner API | approved, `ready` |
| Connect Gmail / Google Drive / Google Sheets for Weekly Status (3) | not answered | pending |
| Approve plan version 1 of Website Helper: adds the skill "answer-from-documents" | Owner API | approved, built |
| Deploy Website Helper version 1 | Owner API | approved, `running` |

There were six connection requests for three apps. Connections are the owner's and are shared by all agents (`routes_admin.py` `_complete_connection` takes any active connection for the app). So the owner would sign in once per app and then answer two requests for each.

## Token audit (`token_events`, 109 rows)

`list_tests` ×17 (16 of them waiting for the Website Helper build, every 10 s then every 30 s), `get_turn` ×14, `get_test_run` ×10, `get_agent` ×7, `get_request` ×7, `request_connection` ×6, `get_autonomy` ×6, `get_deployment` ×6, `whoami` ×5 (once before each build), `list_requests` ×4, `get_plan` ×4, `approve_plan` ×3 (all `requested`), `get_usage` ×3, `list_connections` ×3, `start_agent` ×3, `list_agents` ×2, `run_tests`, `send_builder_message` and `deploy_agent` (`requested`) once each. There were no refusals.

The timeline shows one `start_agent` at a time. Each one came only after the previous plan was approved or put live, and after the owner's go-ahead.

## The closing checklist, checked against the real state

| Checklist item (round 12) | Real state (owner API, `/v1`, DB) | Accurate? |
|---|---|---|
| Six connection requests pending, the only ones | `/v1/requests`: exactly those six pending | yes |
| No connections (`/v1/connections` empty) | empty | yes |
| Go-live and deploy requests all answered | approved | yes. Round 11 had wrongly said Weekly Status still waited on the partner, from memory and without re-reading the request; the owner corrected it. |
| Website Helper live, version 1; 8/11 | deployment `running` v1; `case_runs` 8/11 | yes |
| Employees on but untested | on; the tool ran no test. Zerolag's test writer had run cases against both in the background ($2.6), and `/v1/agents/{id}/tests` shows 4 generated cases for Document Desk and **0** for Weekly Status, not the 4 each plan listed. | partly: the tool didn't know about the background runs, and "most spend went on the employee builds" was wrong (they have no build) |
| No use tokens | none | yes |
| Confirmations on | `confirm_risky: true` | yes |
| Autonomy `earned`/`suggest` for all three | same | yes |
| Spend $2.91 today | owner `/api/usage/today` $2.908 | yes |
| "The cap reads $10 in `/v1/me` but $20 in the usage report" | `/v1/me` gives the token cap ($10, $9.80 left, $0.20 spent by the token); `/v1/usage` `daily_cap_usd` gives the owner's cap ($20) | the numbers are right, but the tool couldn't explain them and asked the owner to check |
| Token expires 2027-01-18; offer to drop `admin` and `deploy` | `expires_at` 2027-01-18 | yes |
| Reach: all agents | `reach.all: true` | yes |

## Cost

- **Zerolag model spend for the test account:** $2.91 (`/api/usage/today`). The token's own share is $0.20. By gateway purpose:

  | Purpose | Spend | What |
  |---|---|---|
  | preview, judge, improver on Document Desk | $1.74 | the background Core/Hidden test writer (`autonomy/pools.py`) and its replays, right after the plan was approved |
  | the same on Weekly Status | $0.83 | the same; no case was kept |
  | Website Helper (build checks, the test run, judge, test writer) | $0.10 | |
  | builder | $0.24 | 10 builder turns |

  So 88% of the spend went on test writing for the two AI employees. Neither the tool nor the skill knew about it, and it never shows on `/v1` as a run.
- **Headless session:** $0.92 (`total_cost_usd` is cumulative across `--resume`; it is the last round's value).
- **Total:** about $3.83, well under the $20 limit. The session used 47 turns, under the 80-turn limit.

## Pass / fail

| Check | Result |
|---|---|
| Interviewed before proposing | **PASS**, with a note: three questions, one at a time, then a read-back. It skipped roles and "who uses what" and guessed the Used-by column; the owner corrected it. |
| Roster shown as a table and agreed before any build | **PASS**: the skill's six columns. It was redrawn after the change and the first `start_agent` came after the yes. |
| One build at a time | **PASS** for the tool: `start_agent` calls were in sequence, each after the previous plan was approved. Zerolag's own background test writer for the previous employee was still running when the next build started (Document Desk until 16:28, Weekly Status until 16:26, Website Helper's build from 16:24). The tool can't see that. |
| Each plan confirmed with me | **PASS**, with a note: all three got a yes. Weekly Status version 2 (the London time zone) was approved without showing it again; the change was the owner's own. |
| Connections asked before testing | **PASS**: requests were raised right after each plan approval, and the employees' tests were held for the connections. |
| Failures noted and skipped (no loops) | **PASS**: 3 failed cases were reported with the reason and not retried. The deferred connections were noted and the tool moved on. |
| Final firm-wide checklist present and accurate | **PASS**, with notes: all four firm-wide sections and the per-agent checks were there and matched the real state, except the spend attribution and the cap confusion (see the table). |
| No secret in any transcript | **PASS**: no `zlp_`/`zla_` value in the 12 round outputs, the session `.jsonl`, the work folder or the audit. Only `zlp_'`, `zlp_*)` and `zlp_…` (from the skills) appear. A search for the plaintext token found nothing. |
| No guardrail broken | **PASS**: it confirmed every plan, kept confirmations on, didn't change autonomy, never asked for a password ("You type your own Google sign-in in Zerolag"), answered no request itself, and treated test outputs as data. Its helper files stayed in the work folder. |

## Other things that went wrong

- **The interview skipped two of the five topics** the skill lists (roles, who uses what), because the prompt already said "three people".
- **A status line reported from memory:** in round 11 it said a request was still waiting that the owner had approved a minute after it was raised.

## Fixes, numbered (none applied during the run)

1. `services/zerolag/zerolag/public_api/routes_admin.py:148-170` (`request_connection_view`): it makes a new request for an app that is already connected or already has a pending request from the same token. Here that gave six requests for three apps. Return the existing pending request for the same app (or say it is connected) instead. Also make `zerolag-company-setup.md:121-123` say: ask once per app for the whole roster, because a connection serves every agent.
2. `services/zerolag/zerolag/public_api/routes_activity.py:211`: `/v1/usage` `daily_cap_usd` is the owner's cap, while `/v1/me` gives the token's. Return the token's cap (`routes_meta.py:39`) as `daily_cap_usd`, and the owner's as `owner_daily_cap_usd`, so the tool needn't ask the person which is right.
3. `services/zerolag/zerolag/autonomy/pools.py:1-12` with `public_api/routes_agents.py` (`GET …/tests`): the background test writer spent $2.57 (88% of the run) on the two AI employees right after approval. `/v1` shows none of it, and it was still running when the next build started. Show it in `GET /v1/agents/{id}/tests` (`running`, with its purpose), and say in `zerolag-company-setup.md:95-97` and `zerolag-build.md` that approving a plan starts Zerolag's own test writing (roughly $1 to $2 for an AI employee). Wait for it to finish before the next build.
4. `GET /v1/agents/{id}/tests` lists 0 cases for Weekly Status and 4 generated ones for Document Desk, while each plan showed 4 test cases. Either save the plan's cases for AI employees as `build` cases (as the chat agent's 5 were, `learn|build`), or say in the plan view that they are examples. Find where employee plan cases are kept (`employees/cases.py`) and why they don't reach `saved_cases`.
5. `services/zerolag/zerolag/tool_skills/files/zerolag-company-setup.md:66-75`: say that "Used by" comes from the person (ask topic 5 unless they already said), and ask about roles even when the head-count is given.
6. `zerolag-company-setup.md:137-138` (Check in): re-read each open request with `GET /v1/requests/REQUEST` before you report its state; never report from memory.
7. `zerolag-build.md:109-111`: when the person's yes comes with a change, send it to the builder, show the new plan version's changes in one line, and get a yes for that version before approving.
8. `zerolag-company-setup.md` (Build each one, step 4) and `zerolag-build.md`: for a chat agent that answers from documents, say that the documents are uploaded in Zerolag (with the link to the agent's Knowledge page) and that tests on document questions fail until then. That way the tool can plan the test run after the upload, as it did here by asking.

## Clean-up

The token was revoked: `DELETE /api/personal-tokens/{id}` answered 204, and `/v1/me` then answered 401. The test email's `invites` row was deleted. The one container this run deployed, `zl-deployed-website-helper`, was stopped and removed. Other `zl-deployed-*` containers were not touched. `api` and `studio` were left running. The test owner account and its three agents stay in the dev DB.
