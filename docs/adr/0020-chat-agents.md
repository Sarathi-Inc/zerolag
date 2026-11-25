# 0020. Chat agents

- Status: proposed
- Date: 2026-11-25
- Issue: [#249](https://github.com/Sarathi-Inc/agent-builder/issues/249)

## Context

Every agent so far does one job per run: an input in, an output out. Phase 15 adds agents people talk to: a conversation of many messages, each answered with the earlier ones in mind, from the UI (#251), from another agent over A2A, and from an MCP client (#250).

Decided on 2026-11-25, when phase 15 was agreed:
- **Each message is one run.**
- **Transcripts are stored encrypted**, like run payloads, and kept **30 days by default**. Each tenant can change that.
- **Logs and traces never see transcripts.**
- **Branching uses `condition` nodes.** A model choosing its own tools waits for a later ADR.

What the platform already has:
- **Runs** are durable workflows with a contract, and every payload is encrypted (#57) and offloaded past a size (#68). Limits, budgets, approvals and the ledger apply to each run.
- **Memory** (#219, #220): `memory.read` and `memory.write`, per person, in categories the spec allows, recalled by meaning.
- **A2A** (ADR 0016) keeps a client's `contextId` with the run, and returns it. **MCP** (ADR 0015) maps each tool call to a run and answers with an envelope `{run, status, output | waiting_on, check_with}`.
- **Streaming:** A2A's `SendStreamingMessage` streams a task's state changes over SSE, read from the runs view every few seconds. Model calls don't stream: the proxy waits for the whole answer.
- **Envelope encryption** with a data key per object, wrapped by OpenBao's transit key: run payloads, files and knowledge originals (ADR 0019).

### Facts checked on 2026-11-25

- **PostgreSQL's `LISTEN`/`NOTIFY`** delivers a payload of up to 8,000 bytes (by default) to every session listening on a channel, when the sending transaction commits. Nothing is stored: a listener that isn't connected misses it.
- **Anthropic's Messages API** and **OpenAI-compatible servers** (Ollama included) both stream an answer as server-sent events, text in small deltas, including with structured output.
- **A2A 1.0.0:** a `contextId` groups tasks and messages into one conversation; the server keeps the client's, or mints one.

## Decision

### 1. A chat agent is a spec with a `chat` section

```yaml
chat:
  reply: answer             # the node whose output is the reply; its output is {reply: string}
  history:
    max_messages: 20        # the newest first, up to both limits
    max_characters: 24000
```

- **The contract is fixed:**
  - the input is `{message: string}` (at most 8,000 characters), plus any optional properties the spec adds;
  - the output includes `reply: string`.

  Publishing checks this.
- **The reply node is a `model` node** whose output schema is `{reply: string}`, optionally with more properties. It's the one node whose answer streams (§6).
- **Everything else is an ordinary workflow:**
  - `condition` nodes branch;
  - connector steps, approvals, knowledge and memory work as in any agent;
  - limits, budget and the ledger apply to each message's run.

### 2. Each message is one run, and the platform supplies the history

- **Sending a message starts a run** of the conversation's agent version, with `input.message`. The conversation stays on the version it started with. A new release applies to new conversations, as it does to triggers that follow a release.
- **The history is a new reference root, `conversation`.**
  - `conversation.history` is a list of `{role: "user" | "agent", text, at}`: the earlier messages, oldest first, trimmed to the spec's window.
  - `conversation.id` names the conversation.
  - Only a chat agent's spec may refer to them. A model node takes them through its input mapping, like anything else.
- **The history is untrusted data.** Earlier messages are what a person typed, and earlier replies are what a model wrote. Both reach a model in the user message, as data (as connector reads and extracted text do), never in its instructions.
- **One message at a time.** While a conversation's run is going, or waiting for an approval, another message is refused with `409 conversation_busy`, saying what it's waiting on. A cancelled or failed run frees the conversation, and its message stays in the history marked as unanswered.
- **The history is gathered at admission.** The gateway reads and decrypts the conversation, trims it to the window, and the run carries it in its (encrypted) payload. A run is a fixed snapshot: it replays the same history, whatever is said later.

### 3. Conversations and transcripts

- **A `conversations` table:** tenant, ID (`cnv_…`), agent and version, owner (the person), channel (`ui`, `api`, `a2a`, `mcp`), the A2A `context_id` if any, state, created and last-message times, and when it expires.
- **A `conversation_messages` table:** conversation, sequence number, role, the run that answered it, and the **text, encrypted**.
  - It uses the same envelope encryption as files: a data key per message, wrapped by the transit key.
  - It's bound to tenant, conversation and sequence (AAD), so a message moved anywhere else doesn't decrypt.
  - Neither the database nor a backup of it holds a transcript in the clear.
- **Only the conversation's owner reads it**, as with memories. Owners and admins see how many conversations there are and how big, not what they say. A run's own record, which anyone who may read the run can see, holds the message and the reply, as any run's input and output do.
- **Logs and traces never see transcripts.** Spans and log lines carry IDs and sizes only (`conversation.id`, `message.seq`, `message.characters`). The streaming relay (§6) logs nothing of what it relays.

### 4. Retention and deletion

- **Kept 30 days after the last message by default.** A tenant sets `conversation_retention_days` (1 to 365) with `platform-db tenant-limits`, the same way it sets its own limits.
- **The `Retention` workflow deletes expired conversations**, their messages first.
- **Deleting a conversation** (`DELETE /v1/conversations/{id}`, by its owner) removes its messages at once. The runs it started keep their own records under run retention, as any run does.
- **Forgetting a person deletes their conversations. Deleting a tenant deletes all of them.** Both work through `agent_worker.deletion`, like memories.
- **Memory is separate.** A conversation forgets when it expires. What an agent should keep about a person goes through `memory.write`, in the categories its spec allows, and the person sees and manages it on the Memory page.

### 5. One conversation, whichever way in

- **REST (#250):**
  - `POST /v1/agents/{id}/conversations` starts a conversation;
  - `POST /v1/conversations/{id}/messages` sends a message and answers like a run start: 201 when it's done, else 202 with the run;
  - `GET /v1/conversations/{id}` reads it, with its messages;
  - `GET /v1/conversations` lists the caller's;
  - `DELETE /v1/conversations/{id}` deletes it.
- **A2A:** a message to a chat agent with a `contextId` continues the caller's conversation with that context ID, or starts one. Without a `contextId`, a new conversation starts, and its ID is the `contextId` returned. Each message is one task, as each is one run. Another caller's context ID is someone else's conversation, never shared: the lookup is per tenant, caller and agent.
- **MCP:**
  - a chat agent's tool takes `{message, conversation?}`;
  - the envelope gains `conversation`, so a client passes it back to continue;
  - without one, a new conversation starts;
  - the tool's description says so, because a model has to carry it.
- **The same rules everywhere:** one message at a time, the same history window, the same owner. A conversation belongs to the person (or API key) that started it, whichever channel they use.

### 6. Streaming replies

- **The reply node's model call streams.** The proxy asks the provider to stream. As the reply's text arrives, the model activity sends it in chunks through **PostgreSQL `NOTIFY`**, on a channel named for the run (`run_<random>`).
- **The gateway relays chunks to the caller over SSE** (`GET /v1/conversations/{id}/stream`, and A2A's `SendStreamingMessage`).
  - It `LISTEN`s only after checking the caller may read the conversation.
  - Chunks are sent as they come, and **never stored**.
  - The stream ends with the run's final state. The stored reply is the run's output, not the chunks.
- **Losing the stream loses nothing.** A client that connects late or reconnects gets the reply as it now stands (`GET`), then the rest streamed.
- **Why `NOTIFY`:** the database is already there, it's open source, and nothing is stored. A broker (NATS, Redis) would be a new service to run and secure, and some carry licence terms the project avoids.
- **Only the reply streams.** Other steps' outputs arrive when they finish, as now. A2A's stream also carries the task's status changes, as it does today.

### 7. What this doesn't do

- **No model chooses its own tools.** A chat agent's steps are its workflow's, so its permissions are what the spec says, reviewed at publish. Tool choice by a model waits for its own ADR.
- **No files in chat** yet. A conversation's messages are text. Files in runs (ADR 0019) stay available to a workflow's steps.
- **No summaries of old history.** The window is the newest messages. Summaries, written by a model, wait until the window is shown to be too small.

## Consequences

- A chat agent is an ordinary agent with a fixed contract and a `chat` section. Everything that protects a run (publishing checks, limits, budgets, approvals, the ledger, encryption) protects each message.
- New pieces:
  - the `chat` section and the `conversation` reference root;
  - two tables, and an encrypted transcript store;
  - the conversations API;
  - A2A and MCP mapping;
  - streaming from the proxy through `NOTIFY`;
  - the chat page;
  - retention and deletion.
- Each message pays a run's overhead: a workflow start and a history read. That's a few tens of milliseconds, small next to a model call.
- The history goes to the model provider with each message, so a longer window costs more tokens. The spec's window bounds it.
- `NOTIFY` is best effort. A dropped chunk makes the live text lag, never the stored reply wrong.

## Rejected alternatives

- **One long-running workflow per conversation**, woken by each message as a signal. Its history grows without bound (Temporal warns past 50,000 events), versions can't change under it, and a conversation that stops halfway holds a workflow open for weeks. A run per message keeps runs short and each message's limits its own.
- **The model provider's own conversation state** (stored threads). Transcripts would live with the provider, outside the tenant's encryption, retention and deletion.
- **Storing transcripts in the runs' payloads only.** Reading a conversation would mean reading every run, and deleting one would mean deleting runs.
- **A message broker for streaming.** A new service to run and secure, for what `NOTIFY` does on the database the platform already has.
- **A model choosing tools in a loop.** Its permissions would be decided at run time, not reviewed at publish. That needs its own ADR.

## Review questions

1. **History window:** 20 messages and 24,000 characters by default. Right?
2. **One message at a time,** with `409 conversation_busy` while a run (or its approval) is going. Or queue the next message instead?
3. **Who reads a conversation:** only its owner, as with memories. Owners and admins see counts only. Agreed?
4. **Retention:** 30 days after the last message, 1 to 365 per tenant. Should 0 (keep nothing, so no history) be allowed?
5. **Streaming through PostgreSQL `NOTIFY`,** never stored. Agreed?
