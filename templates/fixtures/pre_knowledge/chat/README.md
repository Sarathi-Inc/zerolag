# Refund helper

Answers refund questions for customers of a small online shop.

Built with Zerolag from an approved plan. It is a small FastAPI app with no Zerolag
dependency: `prompt.md` holds its instructions, `agent.yaml` its spec, and
`tests/cases.yaml` the test cases it was checked against.

- **Input:** A customer's message about a refund
- **Output:** A short, friendly reply
- **Model:** `anthropic/claude-haiku-5-5`

## Run it

```sh
cp .env.example .env    # then fill in MODEL_API_KEY and AGENT_API_KEY
docker compose up --build    # the agent on port 8000, plus SearXNG for web search
```

`docker-compose.yml` publishes the agent on `127.0.0.1:8000` only. To reach it from other
machines, put a TLS reverse proxy in front of it, or change the port line to `"8000:8000"`.

Or just the agent: `docker build -t agent . && docker run --env-file .env -p 8000:8000 agent`,
or without Docker: `uv run --env-file .env uvicorn --factory app.main:create_app`.

| Variable | |
|---|---|
| `MODEL` | The model, as `provider/model`. |
| `MODEL_API_KEY` | Your Anthropic API key. |
| `MODEL_BASE_URL` | Optional Anthropic-compatible base URL. |
| `AGENT_API_KEY` | The key callers must send. |
| `DATABASE_URL` | Optional; run history goes to SQLite at `data/runs.db` by default. |
| `PUBLIC_URL` | Optional public base URL for the A2A agent card; defaults to the request's URL. |
| `ZEROLAG_TOOLS_URL` | Zerolag's tool gateway, set by Zerolag. Leave it empty to run the tools here. |
| `SEARCH_PROVIDER` | `searxng` (default) or `tavily` (Tavily only). |
| `SEARXNG_URL` | Your SearXNG; `http://searxng:8080` is the one `docker-compose.yml` runs. |
| `TAVILY_API_KEY` | Optional Tavily key: the fallback when SearXNG is down or finds nothing. |

## Tools

The agent's tools are listed in `agent.yaml` (`tools`). They run in one of two modes:

- **On Zerolag** (`ZEROLAG_TOOLS_URL` set): each call goes to Zerolag's tool gateway, which
  checks, limits and meters it.
- **Standalone** (`ZEROLAG_TOOLS_URL` empty, the default here): the agent runs the tools
  itself with `app/zltools/`, copies of Zerolag's own tool code — the same public-address
  checks for `read_page` and `fetch_json` (no private, local or cloud-metadata addresses, no
  ports but 80 and 443, every redirect re-checked), the same size caps and page-extraction
  defences, and the same safe `calculator`. Pages are extracted in at most two worker
  processes, started on first use. `web_search` asks the SearXNG at `SEARXNG_URL`, then
  Tavily when `TAVILY_API_KEY` is set; with `SEARCH_PROVIDER=tavily` it asks only Tavily.
  When neither answers, the tool says "Web search isn't available right now."

A run makes at most 10 tool calls and stops offering tools after 120 seconds.
Tool agents can take up to about 2 minutes per call.

## Call it

Every call except `/health` needs `Authorization: Bearer $AGENT_API_KEY`.

**Users.** Send `X-User-Id: <id>` (1–200 printable characters) to say whose call it is. The agent
doesn't authenticate users: the app that holds the key vouches for them. Anyone with the key can
act as any user, so keep the key on your server. Runs and conversations are kept apart per user:
a run or conversation of another user counts as missing (404).
A call without the header is its own anonymous user; a bad one gets a 400 with
`X-User-Id must be 1–200 printable characters.`

```sh
# Start a conversation, then send messages to it; earlier turns are sent along each time.
curl -s -X POST localhost:8000/v1/conversations -H "Authorization: Bearer $AGENT_API_KEY"
# → {"conversation_id": "conv_…", "created_at": "…"}
curl -s localhost:8000/v1/conversations/conv_…/messages \
  -H "Authorization: Bearer $AGENT_API_KEY" -H 'content-type: application/json' \
  -d '{"message": "…"}'
# → {"run_id": "run_…", "status": "succeeded", "output": "…", "error": null, "conversation_id": "conv_…"}
```

- `POST /v1/runs` with `{"input": "…"}` (and optionally `"conversation_id"`): one message.
- `GET /v1/runs/{run_id}`: one run, with its tokens, latency and any error.
- `GET /v1/runs?limit=20&cursor=…`: run history, newest first; pass `next_cursor` to page. A call with no user header sees only the anonymous user's runs; add `allUsers=true` (to this and to `GET /v1/runs/{run_id}`) to read every user's runs. With a user header the header wins.
- `DELETE /v1/users/{user_id}`: erase everything the agent holds for that user (answers 204; `X-Deleted` counts what went).
- `POST /v1/runs/{run_id}/feedback` with `{"rating": "up"|"down", "correction"?: "…"}` (correction up to 2,000 characters): rate a run you can read (404 "No run with that id." otherwise). One rating per run per user; rating again replaces it and resets its status to `received`. Answers `{"id", "rating", "correction", "status", "statusNote", "createdAt", "updatedAt"}`.
- `GET /v1/runs/{run_id}/feedback`: your own feedback on that run, or 404 "No feedback on that run.".
- `GET /v1/feedback?since=…&limit=50` (key holder only: send no `X-User-Id`, else 403): every user's feedback, oldest update first, as `{"items": [{"id", "runId", "userId", "rating", "correction", "status", "createdAt", "updatedAt", "run": {"input", "output", "conversationId", "createdAt"}, "history": [{"role", "content"}]}], "next": "…"|null}`; pass `next` as `since` for the next page. Writing a status moves an item to the end of the feed, so it re-appears once. `history` holds the conversation turns before the rated run (at most 20 earlier runs; always empty for an agent without conversations).
- `PUT /v1/feedback/{id}/status` with `{"status", "note"?}` (key holder only): record what became of an item (204; 404 if there is no such item). Statuses: `received`, `case_waiting`, `case_added`, `preference`, `duplicate`, `dismissed`, `proposed`, `live`, `reverted`.
- `GET /health`: liveness, no key needed.

## MCP

`/mcp` is an MCP server (streamable HTTP) with one tool,
`send_message(message, conversation_id?) → {conversation_id, reply}`; leave
`conversation_id` out to start a conversation. Point any
MCP client at `http://localhost:8000/mcp` with the header
`Authorization: Bearer $AGENT_API_KEY`.

## A2A

The agent card is at `/.well-known/agent-card.json` (public). Send A2A JSON-RPC
`message/send` (or `SendMessage`) to `/a2a` with the same bearer key. An A2A `contextId` is a conversation:
messages with the same one share their history.

```sh
curl -s localhost:8000/a2a \
  -H "Authorization: Bearer $AGENT_API_KEY" -H 'content-type: application/json' \
  -d '{"jsonrpc": "2.0", "id": 1, "method": "message/send", "params": {"message":
       {"role": "user", "messageId": "1", "parts": [{"kind": "text", "text": "…"}]}}}'
```

Every call, through any of REST, MCP or A2A, is one recorded run in `GET /v1/runs`.

