# The A2A TCK

ADR 0016 §10 (`docs/adr/0016-a2a-adapter.md`), issue #209. The A2A project's own
compatibility kit, [a2aproject/a2a-tck](https://github.com/a2aproject/a2a-tck)
(Apache-2.0) at tag **1.0.0.alpha3**, run over **JSON-RPC** against one agent on the
local stack, `customer-feedback-sentiment` (on Claude Haiku 5.5), on 2026-11-23.

## How it's run

`scripts/a2a_tck.py` runs it. The TCK treats its target as an agent at a host's root
and can't send a token, so the script puts a proxy on 127.0.0.1 in front:
- **paths:** it maps the root onto the agent (`/a2a/agents/{agent}`);
- **credentials:** it adds an A2A token for the local seed user;
- **the card:** it rewrites the card's interface URL to itself, so the TCK's calls come back through it.

Everything else is forwarded as sent. The TCK sends more than the gateway's 120 requests
a minute per caller, so the run is made with `GATEWAY_CALLER_RPM=0`.

The script reads the TCK's JUnit report and **passes only if its failures are exactly
those in `deploy/a2a/tck-expected-failures.txt`**. A new failure fails the run, and so
does an expected one that starts passing.

## Result

| Level | Passed | Failed (all expected) | Skipped |
| --- | ---: | ---: | ---: |
| MUST | 71 | 6 | 158 |
| SHOULD | 4 | 0 | 16 |
| MAY | 3 | 0 | 7 |

*Rerun on 2026-11-25 with push notifications (#214):* MUST went from 66 to 71 passed. The seven push config requirements now pass: create, persist, get, get a missing one (an error), list, delete, and delete again (no error). Two that checked the "not supported" error now skip, as the agent supports push.

**The skips** are what the agent doesn't declare, or can't be checked here:
- **push delivery** (`PUSH-DELIVER-001` to `003`):
  - The TCK's receiver is on `localhost`. A push destination is never loopback (#27), and a config naming one is refused, so the tests skip.
  - Even with it allowed, each test finishes its task with a second message to it, which a run doesn't take (`UnsupportedOperation`, as `CORE-MULTI-004` notes).
  - Delivery is checked instead in `packages/gateway/tests/test_a2a_push.py` and `packages/worker/tests/test_a2a_push.py`, and live on the local stack (#214): the auth headers, a `StreamResponse` with one `statusUpdate`, and retries.
- the HTTP+JSON and gRPC bindings (JSON-RPC only, ADR 0016 review question 2);
- an extended card;
- the TCK's own required extension;
- the error a non-streaming agent gives for streaming (this agent streams).

### Why the six failures are expected

- **Five need the TCK's reference agent:** `TestTextArtifact`, `TestFileArtifact`, `TestFileUrlArtifact`, `TestDataArtifact` and `TestMessageResponse`.
  - They send trigger messages and expect its canned replies, such as a data part `{"key": "value", "count": 42}`, a file, a URL, or a Message instead of a task.
  - A published agent answers with its own result, as its contract says.
- **One is a fault in the TCK:** `CORE-SEND-003`.
  - It says an unsupported media type MUST give `ContentTypeNotSupportedError`, but its requirement sets no `expected_error`, so the runner fails any error.
  - The agent answers `ContentTypeNotSupportedError` (−32005), as the spec says.

## What it found, and what changed

Three things, all fixed in #209:

1. **The extended card.** Cards say `extendedAgentCard: false`, and an operation a card doesn't declare is `UnsupportedOperationError` (−32004; A2A §3.3.4, `CORE-CAP-003`). It had answered `ExtendedAgentCardNotConfiguredError` (−32007), which is for an agent that declares the capability but has nothing configured.
2. **A message naming a task that isn't there.** It must be `TaskNotFoundError` (§3.4.2, `CORE-MULTI-004`), and so it is now, also for a task the caller may not see. A message to a task the caller does have is `UnsupportedOperationError`, because a run takes one input.
3. **`Last-Modified` on a card** (MAY): it's when the version the card describes was published.

The live checks before it found more, fixed in #207 and #208: a run cancelled mid-step
ended failed rather than cancelled, cancelling mid-write hung, and spans were named
with agents' IDs.
