# Walkthrough: your first agent, on a laptop

This takes you from nothing to an agent that drafts a reply on a real model, waits for a person to approve it, sends it, and shows what it cost. Everything runs locally and is open source (ADR 0012 §8, #143).

You need Docker (with Compose) and [uv](https://docs.astral.sh/uv/). The first start downloads the services' images and two small local models (about 700 MB together).

## 1. Start the stack

```bash
docker compose -f deploy/compose/docker-compose.yaml up -d --build
```

The parts this walkthrough uses:

| Service | | |
| --- | --- | --- |
| Keycloak | `http://127.0.0.1:8180` | Sign-in. The dev realm has **alice** (`alice-local-only`): an owner and a `support_lead`. It also has **sam** (`sam-local-only`): a member. Both are in the `acme` organisation |
| Gateway | `http://127.0.0.1:8480` | The API: publishing, runs, approvals (`/docs` for all of it) |
| Worker | | Runs agents: models through the model proxy, costs through the ledger |
| Model proxy and Ollama | | `qwen2.5:0.5b` stands in for the examples' `example_provider` models |
| Builder UI | `http://127.0.0.1:3000` | Build agents in chat, publish and run them, and approve their actions (section 5) |
| Temporal UI | `http://127.0.0.1:8080` | Every run's history (encrypted: decode it with `agent-worker codec-server`) |

## 2. Once: a tenant for the acme organisation

People sign in to a tenant through their organisation. Create one, let `acme` sign in to it, and give it some credit:

```bash
run="docker compose -f deploy/compose/docker-compose.yaml run --rm --no-deps platform-migrate"
TENANT=$($run platform-db create-tenant "Acme" --role agent_builder_app)
$run platform-db map-identity $TENANT http://127.0.0.1:8180/realms/agent-builder acme --role agent_builder_app
$run platform-db grant $TENANT 100 --role agent_builder_app
```

## 3. The whole thing, in one go

```bash
uv run python scripts/walkthrough.py
```

It prints each step: sam and alice sign in, alice publishes [`examples/reply-approval.yaml`](../examples/reply-approval.yaml), sam runs it, the model drafts a reply, sam can't approve it, alice can, and sam sees the result and the cost. The rest of this page shows the same steps by hand.

## 4. By hand

**Sign in.** Keycloak issues the token; the gateway checks it, and finds your tenant through your organisation. Nothing in a request can choose a tenant.

```bash
token() { curl -s http://127.0.0.1:8180/realms/agent-builder/protocol/openid-connect/token \
  -d grant_type=password -d client_id=agent-builder -d username=$1 -d password=$1-local-only \
  -d scope=openid | jq -r .access_token; }
ALICE=$(token alice); SAM=$(token sam)
curl -s http://127.0.0.1:8480/v1/whoami -H "Authorization: Bearer $SAM"
```

**Publish.** Only owners and publishers can. The spec must pass strict validation (warnings refuse it too), and every model must be priced and served. A published version never changes.

```bash
uv run python -c "import yaml,json; print(json.dumps({'spec': yaml.safe_load(open('examples/reply-approval.yaml'))}))" |
  curl -s -X POST http://127.0.0.1:8480/v1/agents -H "Authorization: Bearer $ALICE" \
    -H 'content-type: application/json' -d @-
```

**Run.** Sam starts a run. A small local model takes a few seconds, so the answer is usually `202` with a `status_url`. Follow it until it's `waiting`:

```bash
curl -s -X POST http://127.0.0.1:8480/v1/agents/reply-approval/runs -H "Authorization: Bearer $SAM" \
  -H 'content-type: application/json' -d '{"input": {"message": "I was billed twice this month."}}'
curl -s http://127.0.0.1:8480/v1/runs/<id> -H "Authorization: Bearer $SAM"
```

`pending` holds the draft to approve, its `payload_hash`, who may approve it (`support_lead`), and when the approval expires. The token that resumes the run never leaves the gateway.

**Approve.** Two things are needed: the platform's approve permission (owner or operator), and the approval's own role. Sam has neither, and is refused with a `403`. Alice has both, and approves the exact draft she was shown: a different `payload_hash` is refused.

```bash
curl -s -X POST http://127.0.0.1:8480/v1/runs/<id>/approvals/approve -H "Authorization: Bearer $ALICE" \
  -H 'content-type: application/json' -d '{"decision": "approved", "payload_hash": "<payload_hash>"}'
```

**See the result and the cost.**

```bash
curl -s http://127.0.0.1:8480/v1/runs/<id>/result -H "Authorization: Bearer $SAM"
curl -s http://127.0.0.1:8480/v1/runs/<id> -H "Authorization: Bearer $SAM" | jq '{usage, charges}'
curl -s http://127.0.0.1:8480/v1/runs -H "Authorization: Bearer $SAM"      # sam's runs
```

**See the run's trace.** Every gateway response has an `X-Trace-ID` header. Open <http://127.0.0.1:16686> and search for it, or for the `agent-gateway` service. One trace shows the request, the workflow, the model call through the proxy (with its tokens), and the node it ran for.

`charges` comes from the ledger: what the run was charged, what's held by calls in flight, and the most it can still cost.

## 5. In the UI: build an agent in chat

The same kind of agent, built by describing it, with no spec written by hand (ADR 0013).

**Once:** the builder's model is Claude Sonnet 5.5 ([models](operations/models.md)). Put its key in the repo's `.env` (copy `.env.example`; it's git-ignored, `chmod 600`), then restart the setup job so it stores the key in OpenBao:

```bash
docker compose -f deploy/compose/docker-compose.yaml up -d --force-recreate openbao-setup model-proxy
```

**Sign in** at <http://127.0.0.1:3000> as alice (`alice-local-only`). The page shows your roles and your tenant's agents.

**Describe the agent.** Open **Build**, then **New agent**, and write what it should do, for example:

> Build an agent that drafts a short, polite reply to a customer's message (the message is its only input). A support lead (role support_lead) must approve the exact reply; once approved, send it as a webhook event. If they reject it, send nothing. It returns whether the reply was sent, and the reply.

If something it needs is missing, the builder asks; answer in the chat. A turn takes a minute or two. The builder drafts the spec, writes its tests, checks it with the same strict validator publishing uses, runs the tests, and repairs what fails. You can leave the page and come back: the turn carries on.

**Review it.** The tabs on the right:
- **Draft:** the spec, with what your last message changed.
- **Permissions:** what it may do, in plain words. Here: send a webhook event, at one step, after someone with the `support_lead` role approves the exact reply.
- **Checks:** validation, and the agent's own tests.

To change anything, say so in the chat ("send nothing if the message is empty"). The next turn edits the draft; it doesn't start over.

**Publish.** On **Publish**, confirm you've reviewed the permissions, then **Publish**. The first version is stable straight away: new runs get it. A later version can be made stable, or tried on a share of runs first (a canary).

**Run it.** **Run it** opens the agent's page, with its input prefilled from its contract. Write a customer's message and **Run**. The run's page follows it: here, about a minute to draft the reply on the local model, then it waits.

**Approve it.** **Approvals** shows what's waiting on your approver roles: the agent, who asked, and the exact reply that will be sent. **Approve** (or **Reject**: then nothing is sent).

**See what it did and what it cost.** **Runs**, then the run:
- its status (`succeeded`);
- its result (`"sent": true` and the reply);
- what it was charged, its tokens and connector calls;
- **Open in Jaeger** for its trace, across the gateway, the worker and the model proxy.

The builder's own cost (its model calls) is on its session, under the chat.

**Take it offline.** At the bottom of the agent's page, owners, admins and publishers can **Unpublish** it (or `curl -X DELETE $GW/v1/agents/<id>`). Nothing new starts on it: REST runs, MCP calls and A2A messages are refused, and it leaves MCP's tools and A2A's cards. Its triggers pause and their schedules go. Runs already going finish, unless an owner or operator also cancels them (`?cancel_runs=true`). Its versions, runs and files stay until retention, for audit. Publishing the same spec again brings that version back, and its triggers wait to be turned on again; a changed spec needs a new version.

## 6. From an MCP app: your agents as tools

Any app that speaks MCP 2026-07-28 can use the tenant's published agents as tools at `http://127.0.0.1:8480/mcp` ([ADR 0015](adr/0015-mcp-adapter.md)). Each agent is a tool, with its input and output from its spec and a description that says who approves, if anyone. The four run tools come after the agents: `runs.get`, `runs.result`, `runs.cancel` and `runs.list` (some apps show them as `runs_get` and so on).

### Claude Code

**Sign in through Keycloak** (OAuth, with the pre-registered `mcp-clients` client):

```bash
claude mcp add --transport http --client-id mcp-clients --callback-port 33418 \
  agent-builder http://127.0.0.1:8480/mcp
```

Then, in Claude Code, run `/mcp`, choose **agent-builder** and authenticate. A browser opens on Keycloak: sign in as `alice` (password `alice-local-only`). The token is for `/mcp` only (audience `agent-builder-mcp`): it doesn't work on REST, and a REST token doesn't work here.

*Checked on the local stack (#192):* the 401 names the metadata, which names Keycloak; Keycloak publishes its metadata where MCP clients look, supports PKCE (S256) and `iss`, and shows its sign-in page to `mcp-clients` with PKCE and a `resource`. The browser step itself needs a person.

**Or with a token, for a quick try** (it expires in a few minutes):

```bash
TOKEN=$(curl -s http://127.0.0.1:8180/realms/agent-builder/protocol/openid-connect/token \
  -d grant_type=password -d client_id=mcp-clients -d username=alice \
  -d password=alice-local-only -d scope=openid | python3 -c 'import json,sys; print(json.load(sys.stdin)["access_token"])')
claude mcp add --transport http agent-builder http://127.0.0.1:8480/mcp --header "Authorization: Bearer $TOKEN"
```

For an app with no person signing in, use an API key the same way (`Authorization: Bearer abk_…`).

### What to try

- *"What tools does agent-builder have?"*: the tenant's agents, then the run tools.
- *"Classify this feedback with feedback-sentiment-classifier: The new dashboard is fast, but exporting to CSV fails every time."* On the local CPU model the run takes about a minute and a half. The call answers within 20 seconds with the run's handle, and `runs.result` waits for the run, so the app asks a few times and gets the label.
- *"Draft a reply with customer-reply-webhook to: my order arrived damaged."* The run waits for a `support_lead`, and the app says so: **it can't approve**. Approve or reject it in the UI's **Approvals**, as alice.
- In the UI's **Runs**, these runs show **From: MCP**. In Jaeger, search the `agent-gateway` service by the tag `mcp.method=tools/call`.

*Checked live with Claude Code (#192):* it listed the 11 tools, ran the classifier through to its result (one call, then `runs.result` three times, about 90 seconds), and reported a run waiting on a `support_lead` without trying to approve it.

### The conformance suite

```bash
GATEWAY_CALLER_RPM=0 docker compose up -d --force-recreate gateway   # the suite is fast
uv run python scripts/mcp_conformance.py
docker compose up -d --force-recreate gateway                        # the limit back
```

It runs `@modelcontextprotocol/conformance` at its 2026-07-28 requirements against `/mcp`, with the expected failures in `deploy/mcp/conformance-baseline.yml`; [`evals/mcp-conformance.md`](evals/mcp-conformance.md) has the result and why each expected failure is expected.

## 7. From another agent: A2A

Every published agent is also an [A2A](https://a2a-protocol.org/v1.0.0/specification) 1.0 agent ([ADR 0016](adr/0016-a2a-adapter.md)), at `http://127.0.0.1:8480/a2a/agents/{agent_id}`. Its card is at `{that}/.well-known/agent-card.json`, built from its published spec, and **served only to a caller who may run it**: nobody else learns it exists. The domain's own card, `http://127.0.0.1:8480/.well-known/agent-card.json`, is public and says where agents are, naming none.

**A machine caller uses an API key,** limited to the agents it may call. An admin makes one:

```bash
curl -s http://127.0.0.1:8480/v1/api-keys -H "Authorization: Bearer $ADMIN_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"name": "orchestrator", "roles": ["member"],
       "agents": ["customer-feedback-sentiment", "customer-reply-webhook"]}'
```

(A person can sign in instead, with Keycloak's `a2a-clients` client: its tokens are for A2A only.)

**Then any A2A client can call the agents.** `examples/a2a/orchestrator.py` is one, using only the official SDK (`a2a-sdk`). It classifies a customer's message with one agent and, if it's negative, hands it to another:

```bash
A2A_KEY=abk_... uv run python examples/a2a/orchestrator.py "My order arrived damaged and nobody replies."
# 1. customer-feedback-sentiment: TASK_STATE_COMPLETED -> {'label': 'negative', ...}
# 2. customer-reply-webhook: TASK_STATE_WORKING -> waiting on a support_lead to approve it in the approvals inbox
```

**What the calling agent sees:**
- **A message starts a run, and the task is the run.** One data part is the input, or plain text when the input is one string. The result is an Artifact.
- **A run waiting for a person is `WORKING`,** saying on whom. It's never `INPUT_REQUIRED`: the caller can't approve. Approve or reject it in the UI's **Approvals**; the runs show **From: A2A**.
- **The same `messageId` twice joins its run;** a new one starts another.
- **To follow a task:** `GetTask`, `ListTasks`, `CancelTask`, or a stream (`SendStreamingMessage`, `SubscribeToTask`).
- **Or have its updates pushed** (#214): a push config gives a URL (https, public), and optionally a token and credentials, which come back as `X-A2A-Notification-Token` and `Authorization`. Send it with the message (`configuration.taskPushNotificationConfig`) to hear every update, or create it later with `CreateTaskPushNotificationConfig`. Each notification is a `statusUpdate`: the task's state, never its output, which `GetTask` gives. Failed deliveries are retried for about an hour.

**The compatibility kit:**

```bash
GATEWAY_CALLER_RPM=0 docker compose up -d --force-recreate gateway   # the kit is fast
uv run python scripts/a2a_tck.py --agent customer-feedback-sentiment --level must
docker compose up -d --force-recreate gateway                        # the limit back
```

[`evals/a2a-tck.md`](evals/a2a-tck.md) has the result, and why each expected failure is expected.

## 8. Connect accounts: Gmail, Slack, GitHub, API keys

Agents reach other services through **connections**: an account someone signed in to, or an API key. Open **Connections** in the UI, choose the service, and either sign in at the provider or paste the key. Owners and admins can tick **Shared** to connect an account for the whole tenant. The token or key goes to OpenBao and is never shown again (ADR 0009, amended for #216).

Then, on an agent's page, an owner or admin picks the connection each of its connectors uses (**Connections it uses**). Runs use those bindings, and the run form says when one is missing.

**Signing in to Google, Slack or GitHub needs the provider's OAuth client.** You create it at the provider, once per deployment. [`docs/operations/oauth-clients.md`](operations/oauth-clients.md) has every provider's steps, the redirect URI for each kind of deployment, and Google's Testing / Internal / verified choice. On Compose, for Gmail:
1. Create an OAuth client at the provider. For Gmail, that's Google Cloud Console → APIs & Services → Credentials → OAuth client ID, type *Web application*.
2. Add `http://localhost:3000/connections/callback` as an authorised redirect URI.
3. For Gmail, also enable the Gmail API. While the app is in testing, add yourself as a test user.
4. Store the client:

```bash
OPENBAO_TOKEN=dev-root-token-local-only uv run agent-connections oauth-app gmail \
  --client-id <the client ID>          # then paste the client secret when asked
```

The provider sends you back to `http://localhost:3000/connections/callback`. If another app on your machine also listens on port 3000, `localhost` may reach it instead of the UI. In that case, register `http://127.0.0.1:3000/connections/callback` at the provider instead, and start the stack with the gateway sending people there:

```bash
CONNECTIONS_REDIRECT_URI=http://127.0.0.1:3000/connections/callback \
  docker compose -f deploy/compose/docker-compose.yaml up -d gateway
```

Google lists this address under *Authorised redirect URIs*. Leave *Authorised JavaScript origins* empty: it takes no path, and the UI doesn't call Google from the browser. A Google app in *Testing* signs in only its test users, and their sign-ins last 7 days before they reconnect.

Google Calendar and Google Sheets use the same Google client: store it for each (`oauth-app google_calendar …`, `oauth-app google_sheets …`) and enable their APIs. For **Notion**, create a *public* integration at notion.so/my-integrations with the same redirect URI, and give it only the *Read content* and *Insert content* capabilities: Notion has no OAuth scopes, so that's where its access is limited. Revoking a Notion connection deletes it here; remove it in Notion's settings too.

API-key connectors need nothing more: Resend, **Linear** (a personal API key from Linear's Settings → Security & access), and the notes example.

From the API, the same steps (with `$ALICE` from §4):

```bash
GW=http://127.0.0.1:8480
curl -s -X POST $GW/v1/connections -H "Authorization: Bearer $ALICE" -H 'Content-Type: application/json' \
  -d '{"connector": "gmail", "display_name": "Support inbox"}'
# → {"connection": {..., "status": "pending"}, "authorize_url": "https://accounts.google.com/..."}
# Open authorize_url; Google sends you back to the UI's callback page, which finishes it.
curl -s $GW/v1/connections -H "Authorization: Bearer $ALICE"
curl -s -X PUT $GW/v1/agents/<agent>/bindings -H "Authorization: Bearer $ALICE" \
  -H 'Content-Type: application/json' -d '{"bindings": {"mail": "<connection id>"}}'
curl -s -X DELETE $GW/v1/connections/<connection id> -H "Authorization: Bearer $ALICE"
```

## 9. Knowledge and memory

**Knowledge:** documents agents search.
1. On the **Knowledge** page, an owner or admin creates a source. Give it a key, such as `policies`, so specs can name it (`knowledge.sources: [{source_id: policies}]`), and choose who may read it.
2. Upload a PDF, Word or text document. It's scanned for malware, parsed and indexed in the background, and its status updates on the page until it's *Ready*.
3. Searches by an agent return only passages the person it runs for may read. [`examples/policy-answers.yaml`](../examples/policy-answers.yaml) is a spec that uses knowledge.

**Memory:** what agents remember about you. The **Memory** page shows everything agents stored about you. You confirm pending memories, correct ones that are wrong, and delete one or all. Only you see them: admins see only how many there are.

From the API (with `$ALICE` from §4):

```bash
curl -s -X POST $GW/v1/knowledge/sources -H "Authorization: Bearer $ALICE" -H 'content-type: application/json' \
  -d '{"name": "Policies", "key": "policies", "everyone": true}'
curl -s -X POST "$GW/v1/knowledge/sources/<id>/documents?filename=refunds.pdf" -H "Authorization: Bearer $ALICE" \
  -H 'content-type: application/pdf' --data-binary @refunds.pdf
curl -s $GW/v1/knowledge/sources/<id> -H "Authorization: Bearer $ALICE"     # the version's status
curl -s $GW/v1/memories -H "Authorization: Bearer $ALICE"
```

## 10. Agents that start themselves: schedules and new email

A spec declares its triggers ([ADR 0018](adr/0018-triggers-and-schedules.md)); a person turns one on, and every run it fires runs **as them**, with their access rechecked at each firing. [`examples/weekly-report.yaml`](../examples/weekly-report.yaml) fires every Monday at 09:00, London time, and makes a PDF:

```yaml
triggers:
  monday_morning:
    schedule: { cron: "0 9 * * MON", timezone: Europe/London }
    input:
      week_of: { ref: trigger.scheduled_at } # the firing's time becomes the run's input
      team: { const: Support }
    overlap: skip # last week's run still going? Then not a second one.
```

Publish it, then turn it on. Only owners, admins and operators may: Sam gets a `403`.

```bash
uv run python -c "import yaml,json; print(json.dumps({'spec': yaml.safe_load(open('examples/weekly-report.yaml'))}))" |
  curl -s -X POST $GW/v1/agents -H "Authorization: Bearer $ALICE" -H 'content-type: application/json' -d @-
curl -s -X POST $GW/v1/agents/weekly-report/triggers/monday_morning/enable -H "Authorization: Bearer $ALICE"
# → {"state": "on", "owner": "<alice>", "authorized_until": "<30 days on>", "next_firings": ["...T09:00:00+00:00", ...]}
```

Don't wait for Monday: fire it now. The run goes through the same admission as any other (limits, budget, the owner's access), and the trigger keeps its firings:

```bash
curl -s -X POST $GW/v1/agents/weekly-report/triggers/monday_morning/fire -H "Authorization: Bearer $ALICE"
curl -s $GW/v1/agents/weekly-report/triggers/monday_morning -H "Authorization: Bearer $ALICE" | jq .firings
# → [{"scheduled_at": "...", "outcome": "succeeded", "run_id": "exec_..."}]
curl -s $GW/v1/runs/<run_id>/result -H "Authorization: Bearer $ALICE"   # its report: a PDF file
curl -s -X POST $GW/v1/agents/weekly-report/triggers/monday_morning/pause -H "Authorization: Bearer $ALICE"
```

On the agent's page in the UI, **Triggers** shows the same: turn one on, pause it, fire it, and see its next and last firings. A trigger is paused after 3 failed firings in a row, or when its owner loses access; the owner renews its authorisation every 30 days by turning it on again.

### When an email arrives

A Gmail trigger polls the connected mailbox every 5 minutes (no Google Pub/Sub: nothing outside the deployment calls in), and starts **one run per new email that matches**, as the person who turned it on. It needs a Gmail connection (§8), bound to the connector the trigger names:

```yaml
triggers:
  inbox:
    gmail:
      connector: mail             # one of the agent's Gmail connectors
      labels: [INBOX]             # label IDs every email must carry (INBOX by default)
      subject_contains: "[summary]"   # and/or from_contains; case doesn't matter
    input:
      message_id: { ref: trigger.message.id }
      from: { ref: trigger.message.from }
      subject: { ref: trigger.message.subject }
```

- **From now on.** Turning it on records where the mailbox is; earlier mail never starts a run. Firing it by hand polls now.
- **Once per email.** A run is keyed by the email's ID: two polls seeing it start one run.
- **The run reads the email itself.** The trigger gives the run the email's ID, thread, sender, subject, date, labels and a 200-character snippet; its body and attachments are read by the agent's own steps (`messages.get`).
- **At most 20 emails a poll.** The rest wait for the next, never skipped. If Gmail no longer has the trigger's position (it was off a long time), it starts again from now and its firings say mail was missed.
- **A firing that can't poll fails.** A connection that needs reconnecting, say. Three in a row pause the trigger.

[`examples/inbox-pdf-reply.yaml`](../examples/inbox-pdf-reply.yaml) is one: §11 ends with it.

## 11. Files: in, read, made and out

Runs take files, read them, make them and hand them back ([ADR 0019](adr/0019-files-in-runs.md)). A run never carries a file's bytes, only its reference: `{file_id, name, media_type, size}`.

1. **Upload.** The file is the request's body. It's checked by its bytes (a PDF must be one), stored encrypted, and scanned by ClamAV. Until it's `clean`, nothing can use it.
2. **Run.** A contract marks its file inputs (`format: file`, with the types it takes). At admission, each one must be **the caller's own**, clean, and of a type and size the contract allows. The run may then use only those files and the ones its own steps make.
3. **Read.** `files.extract_text` returns a document's text (PDF, Word, OpenDocument, RTF, HTML or text) through Tika, up to a number of pages. The text is **untrusted**: a model gets it as data, never as instructions.
4. **Make.** `files.render_pdf` fills an HTML template **written in the spec** (reviewed when it's published, never taken from the run's data) with the run's data, escaped, and renders it in a renderer that reaches no network. The PDF is one of the run's files.
5. **Download.** Anyone who may read the run may download its files, always as an attachment.
6. **Send.** A connector action takes the run's files where its catalog entry says, such as Gmail's `messages.send` `attachments` (at most 10, 18 MB in all). Each must be the run's own and clean; its bytes go into the call, so the connector's sandbox never reads storage. A file a connector returns, like an email's attachment, becomes a run file and is scanned before any step may use it.

[`examples/document-digest.yaml`](../examples/document-digest.yaml) does steps 2 to 4: it reads a document and returns its text and a PDF digest. With `$SAM` and `$ALICE` from §4:

```bash
uv run python -c "import yaml,json; print(json.dumps({'spec': yaml.safe_load(open('examples/document-digest.yaml'))}))" |
  curl -s -X POST $GW/v1/agents -H "Authorization: Bearer $ALICE" -H 'content-type: application/json' -d @-
curl -s -X POST "$GW/v1/files?filename=contract.pdf" -H "Authorization: Bearer $SAM" \
  -H 'content-type: application/pdf' --data-binary @contract.pdf
# → {"file_id": "fil_...", "state": "scanning", "expires_at": "<in 7 days, unless a run uses it>", ...}
curl -s $GW/v1/files/<file_id> -H "Authorization: Bearer $SAM"        # until "state": "clean"
curl -s -X POST $GW/v1/agents/document-digest/runs -H "Authorization: Bearer $SAM" \
  -H 'content-type: application/json' -d '{"input": {"document": "<file_id>"}}'
# → "output": {"text": "...", "pages": 3, "digest": {"file_id": "fil_...", "name": "digest.pdf", ...}}
curl -s $GW/v1/files/<digest file_id>/content -H "Authorization: Bearer $SAM" -o digest.pdf
```

Alice can't start a run with Sam's file (`422`), even as an owner: a run takes only its caller's own uploads. In the UI, the agent's page shows a file picker for each file input: it uploads the file, waits for the scan, and puts the reference in the run's input. The run's page lists the files in its result, each with a download button.

Uploads no run uses are deleted after 7 days. A run's files, and the uploads it used, after 35. Forgetting a person deletes their uploads ([data deletion](operations/data-deletion.md)).

### By email: a PDF in, a PDF back

[`examples/emailed-report.yaml`](../examples/emailed-report.yaml) renders a PDF and emails it. [`examples/inbox-pdf-reply.yaml`](../examples/inbox-pdf-reply.yaml) does all of phase 14 at once: a new email with a PDF attached starts it (§10); it reads the PDF's text, renders a one-page reply about it, and, once a person approves, replies to the sender with that PDF attached. An email without an attachment ends with `status: skipped`.

A step's input lists its attachments with `{ list: [...] }` ([ADR 0004](adr/0004-data-reference-syntax.md)), each built by a `transform` node; the recipient is listed the same way:

```yaml
- id: attachment
  type: transform
  output:
    file: { ref: nodes.render.output.file }
    name: { const: reply.pdf }
  ...
- id: send
  type: connector
  connector: mail
  action: messages.send
  side_effects: true
  input:
    receiver: { list: [{ ref: input.from }] }   # only the sender of the email
    attachments: { list: [{ ref: nodes.attachment.output }] }
    ...
```

With a Gmail connection (§8; Alice's here):

```bash
uv run python -c "import yaml,json; print(json.dumps({'spec': yaml.safe_load(open('examples/inbox-pdf-reply.yaml'))}))" |
  curl -s -X POST $GW/v1/agents -H "Authorization: Bearer $ALICE" -H 'content-type: application/json' -d @-
curl -s -X PUT $GW/v1/agents/inbox-pdf-reply/bindings -H "Authorization: Bearer $ALICE" \
  -H 'content-type: application/json' -d '{"bindings": {"mail": "<the Gmail connection ID>"}}'
curl -s -X POST $GW/v1/agents/inbox-pdf-reply/triggers/inbox/enable -H "Authorization: Bearer $ALICE"
```

Email the connected account with `[summary]` in the subject and a PDF attached (text, not a scan). Within 5 minutes, or at once if you fire the trigger, a run starts and waits at **Approvals** in the UI: the reply goes to the sender, with `reply.pdf`. Approve it, and the reply arrives: "About your document: <its name>", its pages, and how it begins. Pause the trigger afterwards, or it keeps reading the inbox.

The document's text is untrusted. Here it only fills the reply's template, escaped; it can't choose who the reply goes to, nor what's attached.

## 12. Chat agents: conversations, streamed replies and memory

A chat agent is a spec with a `chat` section ([ADR 0020](adr/0020-chat-agents.md)): its contract is fixed (`message` in, `reply` out), and **each message is one run**, given the conversation so far as `conversation.history`. [`examples/helpdesk-chat.yaml`](../examples/helpdesk-chat.yaml) also remembers each person's setup between conversations, through memory. It runs on Claude Haiku 5.5: a message costs a fraction of a cent.

```yaml
chat:
  reply: answer # the model node whose reply streams; its output is {reply: string}
  history: { max_messages: 20, max_characters: 24000 } # the newest, within both
```

**The whole thing, in one go** (it starts by forgetting what this agent remembers about sam):

```bash
uv run python scripts/chat_walkthrough.py
```

It prints each step:
- sam starts a conversation and describes their laptop; the reply **streams word by word**;
- a second message while the first is answered is refused (`409 conversation_busy`);
- a follow-up is answered with the history in mind;
- what it learned is a **memory**, recalled in a new conversation started **over MCP**;
- **over A2A**, the same `contextId` continues the same conversation;
- the conversation is deleted.

**By hand**, with `$SAM` from §4:

```bash
curl -s -X POST $GW/v1/agents/helpdesk-chat/conversations -H "Authorization: Bearer $SAM"
# → {"id": "cnv_...", "agent_version": "1.0.0", "channel": "api", "answering": null, ...}
curl -sN $GW/v1/conversations/<id>/stream -H "Authorization: Bearer $SAM" &   # open it first
curl -s -X POST "$GW/v1/conversations/<id>/messages?wait=0" -H "Authorization: Bearer $SAM" \
  -H 'content-type: application/json' -d '{"message": "My ThinkPad on Ubuntu 24.04 won'"'"'t join the VPN."}'
# the stream: event: ready, then event: delta {"text": "Thanks"} ..., then event: reply {"role": "agent", "text": ...}
curl -s $GW/v1/conversations/<id> -H "Authorization: Bearer $SAM"        # the messages so far
curl -s "$GW/v1/memories?agent=helpdesk-chat" -H "Authorization: Bearer $SAM"
curl -s -X DELETE $GW/v1/conversations/<id> -H "Authorization: Bearer $SAM"
```

- **In the UI:** the agent's page has **Chat with it**. The chat page lists your conversations with the agent, and starts new ones. Replies appear as they're written. A step waiting for an approval shows inline, with Approve and Reject for those who may.
- **Over MCP** (§6): the agent's tool takes `{message, conversation?}`, and its answer includes `conversation`. Pass it back to continue; leave it out to start a new one.
- **Over A2A** (§7): a message's `contextId` is the conversation. The same one continues it, and a new one starts another. Without one, the gateway mints it and returns it. `SendStreamingMessage` streams the reply's text as artifact updates.
- **The rules are the same every way in:** one message at a time, the same history window, and only the person (or API key) who started it reads it. Owners and admins see how many conversations there are (`/v1/conversations/summary`), never what they say.
- **Transcripts are encrypted**, each message with its own key, and kept 30 days after the last message (a tenant sets 1 to 365: `platform-db tenant-limits --conversation-retention-days`). Logs and traces carry only IDs and sizes.
- **History and memory are different.** The history is this conversation's, and it goes when the conversation does. Memory is what the agent keeps about you, in the categories its spec allows; you see, correct and delete it on the **Memory** page.

*Checked live on the local stack (#252):*
- **REST:** the first piece came after 1 to 2 seconds, and the stored reply matched the pieces. A second message was refused with `409`.
- **History:** the follow-up named Ubuntu's own tools (`journalctl -u NetworkManager`).
- **Memory:** it kept "Uses a ThinkPad X1 Carbon running Ubuntu 24.04.", and a new conversation over MCP knew it.
- **A2A:** the second message's reply said what the first had said.
- **In a browser** (Chrome 157): the chat page streamed each reply as it was written, and kept the conversation's history. The file picker uploaded a PDF, waited for its scan, and ran `document-digest` on it.

## 13. On Kubernetes

[`deploy/helm/agent-builder`](../deploy/helm/agent-builder/README.md) runs the platform on a cluster (ADR 0017). It has three profiles (multi-tenant, single-tenant and HA) against your own Postgres, Temporal, OpenBao, S3 and OIDC. An evaluation profile brings its own state for trying it on kind. On a cluster, piece connectors wait for the sandbox launcher's Kubernetes backend (#232).

## What's real here, and what's for development only

**Real, as in production:**
- the sign-in, tenant resolution, roles and the audit trail;
- strict publishing;
- the durable run on Temporal, with every payload encrypted;
- the model call through the proxy;
- the ledger's holds and charges;
- the approval bound to the exact action shown;
- the runs index.

**For development only:**
- **Keycloak** runs in development mode, with known passwords.
- **No packages are built,** so runs start from the published spec, and connector pieces run in the shared piece runtime, not in each run's sandbox. In production the gateway builds and signs a package for each version (`PackageBuilder`), and the worker runs with `SANDBOX_LAUNCHER_URL`.
- **The builder's model is hosted** (Anthropic): your descriptions and drafts go there. **Agents run on Claude Haiku 5.5 by default** (#199): the builder picks it unless you ask for another model, so their model steps' inputs go to Anthropic too. Qwen2.5 0.5B still runs in the stack, for working offline.
- **Malware scanning is ClamAV's signatures**, refreshed by `freshclam`; an upload is usable only once it's scanned. The renderer's fonts are DejaVu only, and it doesn't hyphenate ([ADR 0021](adr/0021-renderer-dependency-licences.md)).
- **Webhooks need a public HTTPS address** (and refuse private ones, #27). An agent's emit step goes to the tenant's webhooks registered for `agent.emit` (#200); with none, the run fails at that step and says so. To try one locally, start the gateway and worker with `WEBHOOK_ALLOW_HTTP=1` and `WEBHOOK_ALLOWED_NETWORKS` set to your receiver's address only.
- **Limits and rechecks:** runs' authorisation is rechecked after an hour (removing a member stops their runs). Limits per caller are in place (120 requests a minute per caller, 100 active runs per tenant, unless an operator sets a tenant's own: `platform-db tenant-limits`).
