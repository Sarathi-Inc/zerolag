# MCP conformance

ADR 0015 §8 (`docs/adr/0015-mcp-adapter.md`), issue #192. The official suite,
[`@modelcontextprotocol/conformance`](https://github.com/modelcontextprotocol/conformance)
(MIT) at **0.2.0-alpha.12**, run at its **2026-07-28 requirements** against the local
stack's `/mcp` on 2026-11-23.

## How it's run

`scripts/mcp_conformance.py` runs it. The CLI can't send a token, so the script puts a
proxy on 127.0.0.1 in front of `/mcp` that adds one for the local seed user (`alice`) and
forwards everything else as sent, `Host` and `Origin` included. The suite sends far more
than the gateway's 120 requests a minute per caller, so the run is made with
`GATEWAY_CALLER_RPM=0` (`docs/walkthrough.md` §6). A first run with the limit on got 429s
from most scenarios: the limit, working.

The expected failures are in `deploy/mcp/conformance-baseline.yml`, **one check at a
time**, never a whole scenario: a scenario's other checks still count. The run passes when
every failure is expected and every expected failure still fails (the CLI's own rule).

## Result

**98 checks pass. The 68 failures and 4 warnings are all expected**, for the reasons below;
the run passes against the baseline (exit 0). 13 of the 50 scenarios are extensions or
pending and aren't scored for 2026-07-28; they're run and baselined like the rest.

What passes includes what this server is about:
- **the stateless core (`server-stateless`, 21 of 25):** `_meta` validation, `server/discover`, unsupported versions (400 and the error), header mismatches, removed methods (404, `-32601`);
- **`tools-list`**, and the **caching** hints on it (`ttlMs`, `cacheScope`);
- **DNS-rebinding protection;**
- **the HTTP header rules** (`Mcp-Method`, `Mcp-Name`): 13 of 14;
- **the Tasks extension's** capability negotiation and wire fields, where the suite can reach them with our own tools.

### Why the expected failures are expected

| Reason | Checks |
| --- | ---: |
| The check calls one of the suite's own fixture or diagnostic tools (`test_simple_text`, `test_image_content`, `slow_compute`, `greet`, `failing_job`, `test_input_required_result_*`, …). This server's tools are the tenant's agents and the four run tools: a fixture check can't run here. | 53 |
| Prompts, resources and completions: not served (agents are tools). Their methods answer `-32601`, as they should. | 14 |
| The token-adding proxy drops a request with a whitespace-padded header; straight to the gateway, the same request gets 200 (checked with curl). | 1 |
| SHOULD-level warnings, each asking for a fixture tool or a resource (the CLI counts them as failures with a baseline). | 4 |

Multi-round input (`input_required`) is never used, by design: an approval is a person's,
in the inbox, never the calling app's (ADR 0015 §5). The suite's `input-required-result-*`
checks all need a fixture tool, so they're in the first row.

## What the suite found, and what changed

Three real faults, all fixed in #192:

1. **A refusal didn't name its request.** The adapter's own refusals (rate limit, no token, wrong version or method) answered with `"id": null`. 2026-07-28 wants the request's id, and an app couldn't tell which request was refused. Now the body is read first, capped at 4 MiB before anyone is signed in, and the refusal carries the id (`sep-2575-http-server-error-jsonrpc-id`).
2. **No DNS-rebinding protection.** MCP says servers MUST validate `Origin`. `/mcp` now refuses a `Host` it doesn't serve (421) and a browser `Origin` it doesn't allow (403) before anything else. It serves its own URL's host and origin, any port on loopback when served on loopback, and what an operator adds (`MCP_ALLOWED_HOSTS`, `MCP_ALLOWED_ORIGINS`). Apps send no `Origin`, and aren't affected.
3. **`tasks/*` from a client that didn't declare the extension** answered `-32602` (unknown task). The extension says `-32021` (missing capability), with the capability named in `data`. Now it does.

And the live check with Claude Code found a fourth: a model in an app can't wait between
checks, so it asked `runs.get` ten times in a few seconds and gave up on a run that took 86.
**`runs.result` now waits for the run**, up to the call's own 20 seconds, and unfinished
answers point to it. The same request then got its result in four calls.

## Every scenario

| Scenario | Passed | Expected failures | Warnings | Skipped |
| --- | ---: | ---: | ---: | ---: |
| `server-stateless` | 21 | 4 | 0 | 5 |
| `completion-complete` | 1 | 1 | 0 | 0 |
| `tools-list` | 4 | 0 | 0 | 0 |
| `tools-call-simple-text` | 1 | 1 | 0 | 0 |
| `tools-call-image` | 1 | 1 | 0 | 0 |
| `tools-call-audio` | 1 | 1 | 0 | 0 |
| `tools-call-embedded-resource` | 1 | 1 | 0 | 0 |
| `tools-call-mixed-content` | 1 | 1 | 0 | 0 |
| `tools-call-error` | 1 | 1 | 0 | 0 |
| `tools-call-with-progress` | 1 | 1 | 0 | 0 |
| `server-sse-multiple-streams` | 1 | 0 | 0 | 0 |
| `resources-list` | 1 | 1 | 0 | 0 |
| `resources-read-text` | 1 | 1 | 0 | 0 |
| `resources-read-binary` | 1 | 1 | 0 | 0 |
| `resources-templates-read` | 1 | 1 | 0 | 0 |
| `sep-2164-resource-not-found` | 2 | 0 | 2 | 0 |
| `prompts-list` | 1 | 1 | 0 | 0 |
| `prompts-get-simple` | 1 | 1 | 0 | 0 |
| `prompts-get-with-args` | 1 | 1 | 0 | 0 |
| `prompts-get-embedded-resource` | 1 | 1 | 0 | 0 |
| `prompts-get-with-image` | 1 | 1 | 0 | 0 |
| `dns-rebinding-protection` | 2 | 0 | 0 | 0 |
| `caching` | 4 | 3 | 0 | 1 |
| `input-required-result-basic-elicitation` | 1 | 1 | 0 | 0 |
| `input-required-result-basic-sampling` | 1 | 1 | 0 | 0 |
| `input-required-result-basic-list-roots` | 1 | 1 | 0 | 0 |
| `input-required-result-request-state` | 1 | 1 | 0 | 0 |
| `input-required-result-multiple-input-requests` | 1 | 1 | 0 | 0 |
| `input-required-result-multi-round` | 1 | 1 | 0 | 0 |
| `input-required-result-missing-input-response` | 1 | 0 | 1 | 0 |
| `input-required-result-non-tool-request` | 1 | 1 | 0 | 0 |
| `input-required-result-result-type` | 1 | 1 | 0 | 0 |
| `input-required-result-unsupported-methods` | 2 | 0 | 0 | 0 |
| `input-required-result-tampered-state` | 1 | 1 | 0 | 0 |
| `input-required-result-capability-check` | 1 | 1 | 0 | 0 |
| `input-required-result-ignore-extra-params` | 1 | 0 | 1 | 0 |
| `input-required-result-validate-input` | 3 | 0 | 0 | 0 |
| `tasks-lifecycle` | 1 | 8 | 0 | 0 |
| `tasks-capability-negotiation` | 3 | 2 | 0 | 0 |
| `tasks-wire-fields` | 1 | 3 | 0 | 0 |
| `tasks-request-state-removal` | 1 | 1 | 0 | 0 |
| `tasks-mrtr-input` | 1 | 3 | 0 | 0 |
| `tasks-request-headers` | 2 | 3 | 0 | 0 |
| `tasks-dispatch-and-envelope` | 4 | 5 | 0 | 0 |
| `tasks-status-notifications` | 0 | 0 | 0 | 1 |
| `tasks-required-task-error` | 1 | 1 | 0 | 0 |
| `tasks-mrtr-composition` | 1 | 1 | 0 | 0 |
| `json-schema-2020-12` | 1 | 1 | 0 | 0 |
| `http-header-validation` | 13 | 1 | 0 | 0 |
| `http-custom-header-server-validation` | 1 | 5 | 0 | 0 |
| **All 50** | **98** | **68** | **4** | **7** |
