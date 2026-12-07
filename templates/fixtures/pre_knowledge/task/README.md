# Refund helper

Answers refund questions for customers of a small online shop.

Built with Zerolag from an approved plan. It is a small FastAPI app with no Zerolag
dependency: `prompt.md` holds its instructions, `agent.yaml` its spec, and
`tests/cases.yaml` the test cases it was checked against.

It works on long tasks in the background. You start a task, and it answers at once with a
task id. The agent keeps working, and you poll for the result, watch it live, or get a
webhook when it is done.

- **Input:** A customer's message about a refund
- **Output:** A short, friendly reply
- **Model:** `anthropic/claude-haiku-5-5`
- **Kind of task:** research. You send a question and it searches, reads and writes a report.

## Run it

```sh
cp .env.example .env    # then fill in MODEL_API_KEY and AGENT_API_KEY
docker compose up --build    # the agent on port 8000, plus SearXNG for web search
```

`docker-compose.yml` publishes the agent on `127.0.0.1:8000` only. To reach it from other
machines, put a TLS reverse proxy in front of it, or change the port line to `"8000:8000"`.
It gives the agent 30 seconds to stop (`stop_grace_period`), so a restart can finish what
it is doing first.

Or just the agent: `docker build -t agent . && docker run --env-file .env -p 8000:8000 agent`,
or without Docker: `uv run --env-file .env uvicorn --factory app.main:create_app`.

| Variable | |
|---|---|
| `MODEL` | The model, as `provider/model`. |
| `MODEL_API_KEY` | Your Anthropic API key. |
| `MODEL_BASE_URL` | Optional Anthropic-compatible base URL. |
| `AGENT_API_KEY` | The key callers must send. |
| `DATABASE_URL` | Optional. Tasks go to SQLite at `data/tasks.db` by default. For Postgres: `postgresql://user:password@host:5432/dbname`. |
| `PUBLIC_URL` | Optional public base URL: used in the A2A agent card and in webhook `result_url`s. |
| `WEBHOOK_SECRET` | Optional. Signs webhooks (`whsec_` and base64 text). Empty: no webhooks. |
| `ZEROLAG_TOOLS_URL` | Zerolag's tool gateway, set by Zerolag. Leave it empty to run the tools here. |
| `SEARCH_PROVIDER` | `searxng` (default) or `tavily` (Tavily only). |
| `SEARXNG_URL` | Your SearXNG; `http://searxng:8080` is the one `docker-compose.yml` runs. |
| `TAVILY_API_KEY` | Optional Tavily key: the fallback when SearXNG is down or finds nothing. |

## Tools

The agent's tools are listed in `agent.yaml` (`tools`). They run in one of two modes:

- **On Zerolag** (`ZEROLAG_TOOLS_URL` set): each call goes to Zerolag's tool gateway, which
  checks, limits and meters it.
- **Standalone** (`ZEROLAG_TOOLS_URL` empty, the default here): the agent runs the tools
  itself with `app/zltools/`, copies of Zerolag's own tool code: the same public-address
  checks for `read_page` and `fetch_json` (no private, local or cloud-metadata addresses, no
  ports but 80 and 443, every redirect re-checked), the same size caps and page-extraction
  defences, and the same safe `calculator`. `web_search` asks the SearXNG at `SEARXNG_URL`,
  then Tavily when `TAVILY_API_KEY` is set; with `SEARCH_PROVIDER=tavily` it asks only
  Tavily. When neither answers, the tool says "Web search isn't available right now."

## Tasks

Every call except `/health` needs `Authorization: Bearer $AGENT_API_KEY`.

```sh
# Start a task. It answers 202 with the task, right away.
curl -s -X POST localhost:8000/v1/tasks \
  -H "Authorization: Bearer $AGENT_API_KEY" -H 'content-type: application/json' \
  -H 'Idempotency-Key: my-first-task' \
  -d '{"input": "…"}'
# → {"id": "task_…", "status": "queued", …}

# Poll it. `progress` shows how far it is; `result` appears once it has ended.
curl -s localhost:8000/v1/tasks/task_… -H "Authorization: Bearer $AGENT_API_KEY"

# Watch it live (server-sent events). Resume after a drop with Last-Event-ID.
curl -sN localhost:8000/v1/tasks/task_…/events -H "Authorization: Bearer $AGENT_API_KEY" \
  -H 'Last-Event-ID: 12'

# Stop it. Asking again, or for an ended task, changes nothing.
curl -s -X POST localhost:8000/v1/tasks/task_…/cancel -H "Authorization: Bearer $AGENT_API_KEY"
```

- `POST /v1/tasks`: start a task. Send `{"input": "…"}` for research, or
  `{"items": [...], "instruction": "…"}` for a batch (up to 1,000 items). Optional:
  `limits` (lower than the agent's, never higher) and `webhook_url`. Send an
  `Idempotency-Key` header and the same key gives you the same task back, so a retry never
  starts a second one. The same key with a different body is refused.
- `GET /v1/tasks/{task_id}`: one task: status, progress, usage, limits, and its result or
  error once it has ended.
- `GET /v1/tasks/{task_id}/items`: a batch's items, with their status and result. Page
  with `limit` and `cursor`.
- `GET /v1/tasks/{task_id}/events`: the live event stream (`status`, `plan`, `note`,
  `tool_call`, `item_done`, `limit`, `cost`). Each event has an `id`; send the last one you saw
  as `Last-Event-ID` to carry on from there. The final `status` event is always the last.
- `POST /v1/tasks/{task_id}/cancel`: stop a task.
- `GET /v1/tasks?status=running&limit=20&cursor=…`: tasks, newest first.
- `GET /health`: liveness, no key needed.

A task is `queued`, `running`, and then ends as `succeeded`, `failed`, `cancelled`,
`stopped` (it hit a limit and gives what it found so far) or `interrupted` (an update to the
agent stopped it; start it again).

## Limits

Each task has limits, so a task can't run away. The agent's limits are in `agent.yaml`
(`task.limits`); a task can ask for lower ones, never higher.

- **Running time:** 30 minutes by default, 240 at most. Time spent waiting in the queue
  doesn't count.
- **Tool calls:** 150 by default, 1,000 at most (searches and page reads).
- **Cost:** $2.00 by default, $20.00 at most.
- **Each batch item:** 5 minutes. A batch has up to 1,000 items, and works on up to
  `item_concurrency` of them at once (4 by default, 8 at most).
- **Tasks at once:** `concurrency` tasks run at the same time (3 by default, 10 at most).
  Up to 100 more wait in the queue; past that, new tasks are refused.
- **Notes:** the agent keeps notes as it goes: up to 200 per task, 2,000 characters each.
- **Expiry:** a task that hasn't finished 24 hours after it was created is ended.

A task that hits a limit ends as `stopped`, with what it found so far.

## Webhooks

Give `POST /v1/tasks` a `webhook_url` (a public `https` address) and the agent calls it
when the task ends. Set `WEBHOOK_SECRET` first. Make one with:

```sh
python -c "import secrets,base64;print('whsec_'+base64.b64encode(secrets.token_bytes(24)).decode())"
```

Webhooks follow the [Standard Webhooks](https://www.standardwebhooks.com) format: the
headers `webhook-id`, `webhook-timestamp` and `webhook-signature`, with a JSON body like
`{"type": "task.succeeded", "task": {"id", "status", "usage", "error"}, "result_url": "…"}`.
Fetch the result from `result_url`. It is relative (`/v1/tasks/task_…`) when `PUBLIC_URL`
is not set, so set `PUBLIC_URL` if your receiver needs a full address.

Check the signature before you trust a message:

```python
import base64, hashlib, hmac, time

def verify(secret, headers, body):  # body: the raw bytes you received
    raw = secret.removeprefix("whsec_")
    key = base64.b64decode(raw + "=" * (-len(raw) % 4))
    stamp = headers["webhook-timestamp"]
    if abs(time.time() - int(stamp)) > 300:
        return False
    signed = f"{headers['webhook-id']}.{stamp}.".encode() + body
    good = "v1," + base64.b64encode(hmac.new(key, signed, hashlib.sha256).digest()).decode()
    return any(hmac.compare_digest(good, s) for s in headers["webhook-signature"].split())
```

If your receiver is down or answers with an error, the agent tries again, after 30
seconds, 2 minutes, 10 minutes, 1 hour, 6 hours and 24 hours: 7 attempts in all, each with
the same `webhook-id`, so you can drop repeats. Each attempt waits at most 10 seconds for
an answer, follows no redirects, and ignores the response body.

## MCP

`/mcp` is an MCP server (streamable HTTP) with three tools: `start_task(input?, items?,
instruction?)`, `get_task(task_id)` and `cancel_task(task_id)`. `start_task` answers at
once with a `task_id`; poll it with `get_task`. Point any MCP client at
`http://localhost:8000/mcp` with the header `Authorization: Bearer $AGENT_API_KEY`.

## A2A

The agent card is at `/.well-known/agent-card.json` (public). Send A2A JSON-RPC
`message/send` (or `SendMessage`) to `/a2a` with the same bearer key. The message text is
the task's input (a data part with `items` makes a batch). The A2A task id is the task id.

```sh
curl -s localhost:8000/a2a \
  -H "Authorization: Bearer $AGENT_API_KEY" -H 'content-type: application/json' \
  -d '{"jsonrpc": "2.0", "id": 1, "method": "message/send", "params": {"message":
       {"role": "user", "messageId": "1", "parts": [{"kind": "text", "text": "…"}]}}}'
```

An A2A push notification URL becomes the task's webhook. It is delivered as a Standard
Webhooks message signed with `WEBHOOK_SECRET`, as above. The A2A push token is ignored:
check the signature instead.

## What survives a restart

Tasks are durable. If the agent restarts (an update, a crash, `docker compose restart`),
the data volume keeps `tasks.db` and `dbos.sqlite` (or your Postgres, when `DATABASE_URL`
is set), and:

- **Tasks** carry on from the last step that finished. A model call or tool call that was
  cut off runs again; one that had finished does not.
- **Progress** (the plan, notes, events and finished batch items) is kept, and the event
  stream picks up where it left off.
- **Webhooks in flight** are kept: an attempt that was waiting to be retried still goes
  out at its time, and a task that ended just as the agent stopped still gets its webhook.

A running task finishes with the plan it started with. If you update the agent, a task
that is already running keeps working under the prompt, tools and limits it started with.
Only new tasks use the new plan. A task left over from a different major version of the
template can't be carried on safely: it ends as `interrupted`, and you start it again.

Keep the data volume. Without it, running tasks are lost.

Task agents don't yet keep users apart: they ignore the `X-User-Id` header (a bad one is still refused with a 400).
