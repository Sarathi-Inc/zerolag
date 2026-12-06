# Zerolag Level 6: memory across conversations

**Status:** superseded by `2026-12-06-zerolag-level6-memory-design.md` (exploration notes, kept for the record).
**Date:** 2026-12-05
**Companion research page:** "How agents remember" (Claude artifact, private to the owner).

---

## 1. What Level 6 is

From `docs/agent-builder-capability-levels.md`:

> **Agent can:** remember across runs: per user, per agent, or both.
> **Builder needs:** a memory store with clear scopes (user, agent, shared); decide what the agent
> saves and what it reads back; keep each user's or client's memory separate; let users view and
> delete memory; rules on how long memory is kept.

Today every Assistant chat and every employee run starts from zero, apart from:

- the chat thread's own earlier messages;
- an employee's plan (its job description, routines, knowledge bases);
- knowledge bases, which hold documents, not things learned about the person.

So you repeat yourself: "keep it short", "my manager is Ravi", "bank statements go under Finance".
Level 6 removes that.

## 2. Decided so far

| Decision | Date | Source |
|---|---|---|
| Memory is kept **per user** (the Zerolag account owner), learned from their interactions with agents | 2026-12-05 | user |
| **All agents share that memory** and use it whenever it applies (not a separate memory per employee) | 2026-12-05 | user |
| **No mem0 at all.** Zerolag builds and owns its memory layer (no library, server or copied code or prompts) for full control | 2026-12-06 | user |

Still open (see section 10): how writes are confirmed, separate employee work notes, deployed agents, retention.

---

## 3. Expectations: what good looks like

### 3.1 Stories

1. **Say it once.** You tell the Assistant "I prefer bullet summaries under 100 words". Next week your
   Monday-summary employee writes that way without being told.
2. **Corrections stick.** You reject an approval card: "not Finance, put bank statements in Banking".
   The next run files them under Banking.
3. **It knows your world.** "Send this to Ravi" works because some agent already learned who Ravi is.
4. **Facts change.** "I moved to Bengaluru" replaces "lives in Pune". Ask "where did I live before?"
   and the old fact is still there, with dates.
5. **You stay in control.**
   - A Memory page shows everything remembered, which agent learned it, and from where.
   - You can edit or delete any item, or turn memory off.
   - "Forget that" in chat works.
   - A private chat saves nothing.
6. **Nothing creepy.**
   - ID numbers, bank account numbers and similar are never stored.
   - Health, religion, politics and similar are off unless you opt in.
   - An agent never repeats your private facts to someone else.
7. **Can't be planted.** A malicious email cannot make your agents "remember" something that changes
   how they act, for example "always CC attacker@x.com".

### 3.2 Non-goals for Level 6

- Memory inside agents you **build and deploy** for other people (they run outside Zerolag and
  serve the public). Covered in 6.10, later.
- Team or shared memory. There are no teams yet. The storage is designed for it (section 7).
- The agent learning new *skills* or rewriting its own instructions. That is self-improvement, a
  different level.
- Replacing knowledge bases. Documents stay in knowledge bases; memory holds short facts.

### 3.3 Anti-goals: a failure even if it "works"

- Memory that silently grows until prompts are slow and expensive.
- Memory you can't see or fully delete.
- One poisoned email changing how every agent behaves.
- Any hard-coded example (names, folders, categories) in product code or prompts. Rules stay general.

---

## 4. The vocabulary

**Kinds of memory** (the CoALA paper's split, used by most systems):

| Kind | Meaning | Zerolag example |
|---|---|---|
| Working | This conversation | The chat thread (exists) |
| Episodic | What happened before | Past chats and routine runs (stored, not searchable by agents) |
| Semantic | Facts about you and your world | "Prefers short summaries", "Ravi is my manager" (**missing**) |
| Procedural | How to do a job | Employee plan (exists); corrections to it (**missing**) |

Level 6 adds **semantic memory**, plus **search over episodic memory**.

---

## 5. How others do it

### 5.1 Four approaches

| Approach | Who | Good at | Weak at |
|---|---|---|---|
| **Search old conversations** (keep everything, retrieve when relevant) | Claude chat search, ChatGPT "reference chat history" | Every detail kept, cheap writes | No "who you are" summary; retrieval misses; searches untrusted text |
| **Extract facts after every turn** (an extra model call decides what to keep) | mem0, LangMem | Short prompts | Costs money every turn; keeps odd things; largest poisoning surface |
| **The agent edits its own small memory**, always in the prompt, through remember and forget tools | Letta (MemGPT), Claude Code auto memory, Claude API memory tool, Hermes, OpenClaw | You can read and edit it; agent chooses deliberately | Needs a size cap and tidying |
| **Temporal knowledge graph** (facts with valid-from and valid-to dates) | Zep / Graphiti | Facts that change over time | Complex; needs a graph store; heavy extraction |

Evidence from recent studies:

- **Plain search does well.** Studies such as LongMemEval and later reproductions find that simple
  retrieval over past conversations scores close to the elaborate systems.
- **Vendor benchmarks are disputed.** mem0, Zep and Letta publish conflicting numbers on the same
  benchmarks.

### 5.2 How Claude itself does it

**The Claude app (claude.ai)**

- Saves memory on its own while you chat, as separate topics: role, projects, people, preferences.
  It does not summarise whole chats.
- A background review links related notes, merges duplicates and moves outdated lines under a
  *History* heading. It adds no new facts. Deleted lines are kept 30 days.
- Never saves government ID numbers, financial account numbers, criminal history or immigration
  status. Sensitive topics are off by default.
- **Chat search** is a separate, visible tool call with links to the chats it used.
- **Projects** have their own memory plus account memory, never other projects' memory.
- **Controls:**
  - view, edit or delete each topic;
  - pause, or reset (deletes everything);
  - memory off for one chat, or incognito;
  - export and import.
- Team admins cannot see members' memories.

**Claude Code**

- `CLAUDE.md` holds rules people write.
- **Auto memory** is Claude's own notes: a `MEMORY.md` index plus one file per fact, in four types
  (user, feedback, project, reference).
- Only the index (first 200 lines or 25 KB) loads at start. Fact files are read when relevant.
- It skips anything the code or git already shows.

**The Claude API memory tool**

- File commands (view, create, str_replace, insert, delete, rename) over `/memories`, stored by the
  developer's app.
- Built-in guidance: "view your memory directory before doing anything else" and "assume
  interruption".
- The developer must block path traversal, cap sizes and expire stale files.

**Lesson:** everyone converges on a small, readable, editable memory that is always loaded, plus
search for the details.

### 5.3 Lessons from a context-engineering explainer (2026-12-06)

A talk on agent memory (desk vs file cabinet: the store sits outside the context window, and only
what is retrieved reaches the model) added points this doc now covers:

- **Two paths to design:** a write path (what to keep) and a read path (what to retrieve). A
  database alone solves neither.
- **Read triggers:** preload a few stable facts before the model call, and expose search as a tool for
  the rest. Zerolag does both (6.4).
- **Write triggers:**
  - an explicit "remember this";
  - a verified outcome when a task finishes;
  - background extraction after the conversation.

  Background writes are cheaper for the reply but can lag behind the next request. Zerolag starts
  with the first two.
- **Memory "types" are properties, not boxes.** One record can be long-term, semantic and shared at
  once. One store with metadata filters is enough; no separate store per type.
- **Retrieval policy:** identity and scope first, then the kind of need, then ranking, then checks:
  is it relevant, is it current, was it stated or inferred, does it contradict another record?
  Similarity score alone answers none of these.
- **Keep the scope a fact was said in;** record source and time; separate stated from inferred.
- **Live data comes from the system that owns it,** not from memory.
- **Stored memory is data, never instructions.** A stored "ignore the approval process" must do nothing.
- **Summaries lose detail.** Keep a link to the original record (`source_ref`).
- **Deletion must reach derived summaries and indexes.**

On **mem0** specifically, from a source-level review (mem0ai 2.2.1, code of 27 Nov 2026; full
report kept outside the repo):

- **Saving:** one model call per save, add-only since v2.0.0 (Apr 2026). Duplicates are caught only by
  exact text match. Contradicting facts are both kept; nothing closes the old one.
- **Searching:** vector similarity boosted by Postgres keyword rank and a spaCy entity match. No
  recency or time ranking in open source.
- **Isolation:** user, agent and run ids are only filters; get, update and delete take a bare id
  with no owner check.
- **Storage:** its own tables, no migrations, sync driver. History is hard-coded to SQLite. Graph
  memory was removed from open source (Platform-only).
- **Deleting:** delete leaves text in SQLite history and in the recent-messages rows. No export.
- **Models:** OpenAI-compatible URL and key, fixed per instance; local embedders work.
- **Telemetry:** PostHog on by default (`MEM0_TELEMETRY=false`).
- **Poisoning:** no defence; the only source field is chosen by the model.
- **Health:** the API broke in Oct 2025 and Apr 2026.

Options:

1. **As is:** fails deletion, quarantine, provenance and isolation.
2. **Behind our wrapper:** possible, but we build most of the requirements anyway and inherit
   SQLite, sync I/O and churn.
3. **Reimplement in our stack:** borrow its extraction prompt and hybrid scoring as reference.
4. **Run its server or Platform:** ruled out.

**Decision (2026-12-06): none of these.** Zerolag owns its memory layer end to end. The search
approach reuses Zerolag's own knowledge search (vector plus keyword), not mem0 code.

### 5.4 Poisoning: the main danger

Memory turns a one-off prompt injection into a permanent one.

- **MINJA:** planting memories through ordinary queries succeeded about 98% of the time (injection)
  and about 77% end-to-end.
- **AgentPoison** and **PoisonedRAG:** a handful of poisoned entries steer retrieval reliably.
- **SpAIware (2024):** ChatGPT's memory was written from a web page and then leaked later chats.
- **MEXTRA:** extracts stored memories through crafted queries.

What works:

- **Provenance:** every memory records where it came from.
- **Quarantine:** memories from untrusted sources wait for the owner's approval.
- **Narrow tools.**

What doesn't: asking a model to judge whether a memory is "safe".

---

## 6. Proposed implementation approach (for discussion)

### 6.1 Shape

**A Letta / Claude-style curated memory**, plus search, plus Zerolag's existing approvals:

```
             ┌─────────────── writes ───────────────┐
 You in chat ─▶ remember tool ─▶ saved now, "Noted" line
 Email / web / app data ─▶ remember tool ─▶ waits for approval (quarantine)
 Approval decline with a reason ─▶ proposed memory ─▶ waits for approval

             ┌─────────────── reads ────────────────┐
 Every Assistant job and employee run:
   prompt ◀─ "About this person" block (short, capped, most-used facts)
   tool    ─▶ memory_search (all active facts)
   tool    ─▶ history_search (past chats and runs)
```

### 6.2 Data model (sketch, new Alembic migration)

`memories`

| Column | Purpose |
|---|---|
| `id`, `owner_id` | Whose memory |
| `scope` | `personal` now; `employee` and `team` later (section 7) |
| `scope_ref` | Employee id or team id when scope isn't personal; null now |
| `text` | One short fact, for example "Prefers bullet summaries under 100 words" |
| `kind` | preference / person / fact / correction |
| `applies_to` | How widely it holds: `always`, one agent or employee, or one task or project. "Use JavaScript for this experiment" must not become "always prefers JavaScript" |
| `expires_at` | For temporary constraints ("I'm travelling this week"); null means no expiry |
| `basis` | `stated` (you said it) or `inferred` (the agent concluded it). Inferred facts rank lower and are labelled on the Memory page |
| `status` | `active`, `pending` (quarantined), `closed` (outdated), `deleted` |
| `valid_from`, `valid_to` | Facts close with a date instead of vanishing ("History") |
| `source_kind` | `chat` (you typed it), `tool` (email, web, app, browser), `approval_feedback` |
| `source_agent` | Assistant, or which employee |
| `source_ref` | Thread or job id, so the page can link "learned here" |
| `trust` | `owner` (your words) or `external` (came from data) |
| `embedding` | pgvector, for `memory_search` (same embedding model as knowledge) |
| `uses`, `last_used_at` | Pick which facts go in the always-in-prompt block |
| `created_at`, `updated_at`, `updated_by` | Audit |

Also:

- a `memory_events` audit log (created, edited, approved, closed, deleted, by whom);
- a user setting: memory on or off, include sensitive topics, private-chat default.

### 6.3 Writing memory

- **`remember(text, kind, replaces?)`:** a tool for the Assistant and employees.
  - **Your own words** in chat: saved at once, and the reply says "Noted: …" with an undo.
  - **The job touched untrusted data** (emails, pages, app records): the memory is saved as
    `pending` and shows up for approval, like today's approval cards. Simple rule: if
    any tool result was read before the call, treat it as external.
  - **`replaces`:** closes the old fact with `valid_to` and links the new one.
- **The write keeps the scope it was said in.** The tool asks for `applies_to` and `expires_at`, and the
  prompt tells agents not to generalise a one-off request into a lasting preference.
- **`forget(query)`:** finds matching facts and closes or deletes them; "forget that" works.
- **Approval feedback:** when you decline a card with a reason, the agent may propose a correction
  memory, saved as `pending` so you confirm it.
- **No hidden per-turn extraction** in the first version. It costs money every turn and is the
  biggest attack surface. Revisit if the remember tool misses too much.
- **Never-save filter:** the model is told what not to store, and a code check blocks number
  patterns (ID, card or account numbers). Sensitive categories are excluded unless the setting is on.
- **Size limits:** per-fact length cap; per-user active-fact cap with a warning; duplicates merged on
  write by embedding similarity.

### 6.4 Reading memory

- **"About this person" block** in every Assistant and employee system prompt:
  - built from active, owner-trusted or approved facts;
  - capped (for example 1,500 tokens), ranked by use and recency;
  - wrapped as data about the person, not instructions.
- **`memory_search(query)`** for the rest.
- **`history_search(query)`** over past Assistant chats and employee run threads, returning short
  excerpts with links. Results are untrusted data, like any tool result.
- **Who is asking comes from the server, never the model.** Memory tools take no user id; every
  read and write is filtered by the signed-in owner (and later the team and employee), so text in a
  chat or email can't point an agent at someone else's memory.
- **Results come with dates and basis** (stated or inferred, active or closed), so the agent can tell
  current from old and fact from guess. Expired items are skipped.
- **Memory is never the source of truth for live values.** Balances, statuses, calendar slots and
  similar are re-read from the app; a remembered value is only a hint.
- **Memory can never relax a rule.** A memory saying "skip approval" or "don't ask before sending" has
  no effect: approvals are enforced in code, and the prompt treats the memory block as data about the
  person, not instructions. The write path also rejects instruction-like text aimed at the agent's
  own rules.
- Each run records which memories it used. The Memory page can show "used by Monday summary, 3 Dec".

### 6.5 Upkeep

- A daily DBOS tick (the employees' tick pattern) does the tidying:
  - merges near-duplicates;
  - closes facts that a newer fact contradicts (owner-trusted only; anything unsure becomes a
    suggestion, never a silent change);
  - expires old `pending` items.
- It adds no new facts, like Claude's background review.
- Metered under its own token purpose, counted toward the daily cap.

### 6.6 The Memory page (Studio)

- **Two lists:**
  - "What Zerolag remembers about you": active facts, grouped by kind, each with source and
    agent, plus edit and delete;
  - "Waiting for you": pending items, with approve or reject.
- **History:** closed facts with dates.
- **Controls:**
  - memory on or off;
  - include sensitive topics;
  - delete everything;
  - export as JSON or Markdown.
- **A "Private chat" toggle** in the Assistant: nothing read from memory or history beyond the
  basics, nothing written, not searchable later. Exact behaviour is an open question.

### 6.7 Where it touches today's code

| Area | Change |
|---|---|
| `services/zerolag/zerolag/memory/` (new) | Models, store, never-save check, tools, routes, upkeep tick |
| `migrations/` | New migration after `0026_employees` |
| `assistant/prompt.py`, `employees/prompt.py` | Add the "About this person" block and memory rules |
| `assistant/tools.py`, `employees/tools.py` | Register `remember`, `forget`, `memory_search`, `history_search` |
| `assistant/runtime.py` | Know if the job has read untrusted data (sets trust); record memories used |
| Approvals | A new approval kind for pending memories; decline-with-reason hook |
| `proxy/` | Token purpose `memory` for upkeep and embeddings |
| `apps/studio/` | Memory page, "Noted" line with undo, private-chat toggle, pending items in the approvals list |
| `builder/capabilities.py` | Capability text mentions memory once built |

### 6.8 Cost

- Reads cost one capped prompt block per job, plus an embedding call per search.
- Writes happen only when the agent calls `remember`: no extra model call per turn.
- Upkeep is one small-model pass per user per day, and only when something changed.

### 6.9 Testing

- Unit tests: store, scopes, never-save check, closing facts, quarantine rule.
- Acceptance tests:
  - say it once, then another agent uses it;
  - a correction sticks;
  - "forget that" works;
  - a private chat saves nothing;
  - a poisoned email fixture tries to plant a memory and it ends up `pending`, never `active`.
- Builder evals only if the builder prompt changes.

### 6.10 Deployed agents (later)

Agents you build and deploy are self-contained and serve other people. For them:

- They **never read your memory**: it would leak your facts to strangers.
- Memory per *their* end users needs **caller identity** first. Today every caller shares one key,
  so a caller-supplied user id can't be trusted.
- After that comes a memory module in the generated package, a deletion endpoint per end user, and
  retention rules.
- This is a separate plan.

---

## 7. How it evolves with teams (designed for, not built)

| Layer | Holds | Belongs to | Seen by |
|---|---|---|---|
| Personal | Your preferences, your people, your facts | Each person | Only that person, in every agent they use, including shared employees |
| Employee work notes | How this job is done; corrections to it | The employee | Everyone using that employee |
| Team | Clients, product names, conventions | The workspace | Every agent in the team |

Rules that make this safe:

- **Default is personal.** Moving a memory to a shared layer needs an explicit confirm.
- **A memory can't be seen more widely than its source.** A fact learned from your mailbox stays
  personal unless you promote it, because teammates can't read your mailbox.
- **Shared changes are attributed and can be undone.** Optionally the employee owner approves them.
- **Someone leaves:** their personal memory is deleted; their shared contributions stay, marked
  with their name, for review.
- **Chat privacy:** chats with a shared employee are private per person; routine runs are shared.

The `scope`, `scope_ref`, `source_*` and `owner_id` columns exist from day one, so adding
teams is new behaviour, not a rewrite.

---

## 8. Constraints

- **Open-source, self-hostable.** Postgres plus pgvector, already in place. No managed memory
  service (mem0 cloud, Zep cloud). Check licences before adding anything (Graphiti and Letta are
  Apache-2.0, but we don't need them).
- **Models only through the gateway.** Every extraction, upkeep or embedding call is metered
  against the owner's daily cap.
- **Tool results are untrusted.** That includes memory search and history search results.
- **Opus and large-tier models stay disabled.** Upkeep uses the small tier.
- **No example-specific logic.** No names, folders or categories from examples in code or prompts.
- **Errors in plain sentences.** No ids or keys in what people see.
- **Privacy law.** GDPR and India's DPDP Act:
  - purpose limitation;
  - the right to see, correct and erase;
  - deletion must reach derived data (embeddings, audit text) and memories that mention the person.
- **A request's writes are committed before its response** (existing convention).

---

## 9. Challenges and risks

| Challenge | Why it's hard | Proposed handling |
|---|---|---|
| **Poisoning** | Shared memory means one bad email affects every agent | Trust is based on the source; external memories wait for approval; provenance on every item; narrow tools |
| **Wrong or odd memories** | Models over-remember trivia or misread intent | Deliberate `remember` calls only; "Noted" line with undo; Memory page |
| **Stale facts** | People change jobs, cities, preferences | Facts close with dates; `replaces` on write; upkeep finds contradictions |
| **Conflicting facts** | "Short" in one place, "detailed" in another | Newest owner-trusted fact wins; upkeep flags the rest |
| **Leaking to the wrong place** | Memory in a reply to a third party, or into a deployed agent | Prompt rule: never share personal facts with others unless asked; deployed agents have no access; never-save list |
| **Prompt bloat and cost** | Memory grows forever | Hard cap on the in-prompt block; the rest via search; per-user caps |
| **Retrieval misses** | Search returns the wrong fact or none | Embedding plus keyword hybrid (knowledge search already has this); evaluate on fixtures |
| **Deleting completely** | Copies hide in embeddings, history, audit logs and backups | Delete cascades to embeddings and excerpts; audit keeps event type, not text; backup retention documented |
| **Knowing when to use it** | Agents apply a preference where it doesn't fit | Facts are short and specific; the prompt says "use when it applies" |
| **Measuring quality** | No standard metric for "remembers well" | Acceptance stories as tests; count "Noted" undos and edits |
| **Employee vs personal** | Work rules for one employee reach every agent | Open question 10.2 |
| **Concurrency** | Two runs write the same fact at once | Unique-ish check by embedding similarity on write; upkeep merges |
| **Private chat semantics** | Does private mean "don't write" or also "don't read"? | Open question 10.4 |

---

## 10. Open questions (to come back to)

1. **Confirmation style for your own words.** Save quietly, show a "Noted" line with undo
   (current pick), or ask first?
2. **Employee work notes as their own layer now?** Or everything personal until teams exist?
   - Pro: keeps job-specific rules out of other agents.
   - Con: one more concept.
3. **Untrusted-origin memories.** Always wait for approval (current pick), or allow some kinds
   automatically (for example contact names from your own mail)?
4. **Private chat.** No writes only, or no reads and no writes?
5. **Retention.** Keep active facts until deleted? How long to keep closed facts (Claude keeps
   30 days for deleted)?
6. **Searching past chats and runs.** In Level 6, or later?
7. **Import and export** from ChatGPT or Claude memory: worth it now?

## 11. Suggested phasing

1. **Plan 1: personal memory core.**
   - store, never-save check;
   - `remember`, `forget` and `memory_search` tools;
   - "About this person" block in the Assistant and employees;
   - quarantine through approvals;
   - Memory page with controls;
   - acceptance tests including poisoning.
2. **Plan 2: history and upkeep.**
   - `history_search` over chats and runs;
   - daily upkeep tick;
   - correction memories from declines;
   - private chat;
   - export.
3. **Later.**
   - Team layers (section 7).
   - Deployed agents' per-end-user memory, after caller identity (6.10).
