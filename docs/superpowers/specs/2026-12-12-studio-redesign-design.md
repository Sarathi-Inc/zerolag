# Studio redesign: the landing page's look, and one home for every thing

Date: 2026-12-12. Status: draft for the user's approval. Approach A (four stages) chosen by the user.

## Intent

The landing page (zerolag.chittansh.com) now promises CXOs "work you can hand over and stop
checking". The Studio behind it still looks like the old builder (violet, Geist, wave motifs) and
repeats itself: the agent list appears in four places, there are eight ways to start an agent, two
composers on Home, approval cards in six places, "Always allowed" on three pages, two numbered
version lists per agent, two meanings of "Memory", and 13 tabs on an agent (four of them
placeholders). A senior leader should be able to read Home in thirty seconds, hand work over in one
box, and always know where a thing lives.

Two goals:
1. **One look.** The Studio takes the landing page's visual language: Manrope with Libre Baskerville
   italic accents and JetBrains Mono for data, off-white paper, near-black pill buttons, indigo for
   action, jade for proof, and one deep-ink "bold moment" per screen.
2. **One home per thing.** Every piece of information and every action lives on exactly one page.
   Anywhere else it appears only as a count or a link that goes there.

## Visual source of truth

The approved clickable prototype:
`docs/superpowers/specs/assets/2026-12-12-studio-redesign-prototype.html` (published privately as
https://claude.ai/artifact/KQMMhDV2Z629fCka47zHUm, version 4). Its "Where everything lives" screen
(`#map`) is the information architecture in table form. Port its look, copy and structure; its example
data ("Northwind", the four AI employees) is illustration only and never goes into product code
(see the no-example-specific-logic rule). Screens not drawn in it (Settings, the deployed-agent
workspace) follow the same rules and the descriptions below.

## Where everything lives

| Thing | Its one home | Elsewhere, only a pointer |
|---|---|---|
| What needs you now | Home | Count beside Home in the sidebar |
| The team's feed and this week's results | Home | — |
| A one-off task: plan, OK, result | Delegate | A dot on Delegate in the sidebar; a receipt line in Home's feed |
| OKs from AI employees and agents; "Always allowed" | Approvals | Count in the sidebar; a link in the conversation that asked |
| The list of AI employees and deployed agents | Agents | One status line on Home; ⌘K finds any of them |
| Creating an agent; templates | Agents › New agent | "Make it an AI employee" at the end of a Delegate task |
| An AI employee's conversations and routine runs | its Work tab | Headlines in Home's feed |
| What it does: job, routines, app accounts, rules, what it asks first, knowledge it reads | its Role tab | — |
| Versions, saved tests, feedback, proposals, undo | its Learning tab | "vN · x/y tests" in its header; a line on Home when a proposal waits |
| Company documents and company terms (ontology) | Knowledge | Each agent's Role picks which collections it reads |
| What Zerolag remembers about you | Memory | Count beside Memory; a line on Home when memories wait; the memories a Delegate task used, beside that task |
| App accounts, sign-ins, website logins | Connections | Each agent's Role names the accounts it uses |
| Model spend and the daily cap | Usage | Today's meter in the sidebar |
| Profile, time zone, developer keys and gateway | Settings | — |

Removed: Home's two composers; the Assistant's thread list; the sidebar's employee sub-list and
"New agent"; the Templates page (and template cards on Home and in onboarding); the Browser page; the
notifications bell (always empty today); "Always allowed" on the Assistant page, the Tools tab and the
Permissions tab; the employee Settings tab; the deployed agent's Overview, Knowledge, Tools, Browser,
Skills, Memory and Schedule tabs as separate tabs; spend on an agent's overview; the theme picker in
Settings (the sidebar switch stays).

### Shell

Sidebar, top to bottom: logo · workspace switcher (unchanged) · "Search or hand over ⌘K" · Home
(count) · Delegate (status dot) · Approvals (count) · Agents · "Library": Knowledge · Memory (count) ·
Connections · footer: today's spend meter (links to Usage) · the person (links to Settings) with the
theme switch · "A Chittansh AI project" (links to chittansh.com). Below 900px the sidebar becomes a
drawer behind a top bar. ⌘K opens a palette: agents and pages by name, plus "Delegate: <typed text>"
and "Make it a job: <typed text>" (the latter opens New agent with the text).

Routes: `/assistant` and `/assistant/[thread]` redirect to `/delegate`; `/templates` to
`/agents/new`; `/integrations` becomes `/connections` (old path redirects); `/browser` redirects to
`/connections` once stage 4 lands. `/kit` stays but leaves the product shell (dev only).

### Home (a briefing; nothing is done here)

Greeting with the count of things that need you ("Good morning. *Three things* need you.") and one
button, "Hand something over", that opens Delegate. Then:
- **Needs you:** one row per kind, each linking to its home: approvals waiting (→ Approvals),
  an improvement proposal waiting (→ that agent's Learning), a broken connection (→ Connections),
  memories waiting (→ Memory), an agent that stopped (→ its Work). No approve or reconnect buttons
  on Home.
- **Your team:** one line, "N AI employees · x working · y need you · z scheduled · and M deployed
  agents", linking to Agents.
- **This week** (the deep-ink card): jobs done, saved tests passing across live versions, changes
  you approved, changes undone. No spend.
- **Since yesterday:** the workspace feed, newest first: employee runs and their outcomes, proposals,
  your corrections, approvals decided, Delegate receipts. Each line links to where it happened.

### Delegate (replaces the Assistant)

One task at a time, start to finish, with no history list. Ready state: centred hero ("Hand it over.
*Consider it done.*"), one large box, a pointer line ("Uses your connected apps, the web and a
browser · Connections · Remembers N things about you · Memory"), four example tasks, "What happens
when you hand something over" (plans first · asks before it acts · shows its work), and the line that
there is no chat history. If a task is still running from earlier, a pill above the box reopens it.

Running: the task as the headline, the plan with steps ticking (from `share_plan` and `progress`),
each finished step with a one-line detail of what it touched; Stop; a side panel with elapsed time,
step, model spend so far, what has been sent; the app access this task has; the memories it is using
(with "Edit in Memory"). An OK the task needs is shown inline as the deep-ink card with Approve /
Edit / Don't send; a Delegate task's OKs are not listed in Approvals, because the person is watching
the task (if they leave, the sidebar dot turns amber).

Done: the deep-ink receipt (time, steps, sources, spend, what was sent), the result with numbered
sources, Copy / Email it to me / Save to Drive, "Correct this" (saves to Memory, as waiting), the
existing "create an AI employee" offer (opens New agent with the request filled in), and "New task",
which clears the page. A receipt line goes to Home's feed.

"No history" is a presentation rule: threads keep being stored (memory items link to their source,
and the person may delete what a chat taught), but the Studio shows no thread list. Running and
unseen-finished tasks are reachable from the pill; once seen and replaced, a task is reachable only
through its receipt on Home.

### Approvals

Pending cards (unchanged behaviour) and Earlier, as today, plus the one **Always allowed** list for
every agent and AI employee, with Revoke. The approval card's reason text points at the agent's Role
("Its Role says emails that include prices wait for your OK").

### Agents and New agent

Agents: one roster with AI employees and deployed agents, filters, and the only "New agent" button.
New agent (`/agents/new`): a box ("Describe work that repeats"), the one set of templates (cards
fill the box), and "What Zerolag builds" (an AI employee or a deployed agent; the builder picks and
the plan says which). Submitting starts the builder conversation as today.

### An AI employee: Work · Role · Learning

Header: avatar, name, one-line role, status chip, "x/y tests" and "vN" chips linking to Learning.
- **Work:** the conversation and every routine run in one feed (today's Chat tab), with the existing
  thumbs and "Correct this" (a correction becomes a saved test, as today), approval links, and the
  composer.
- **Role:** its job, with "Change its role" (opens the builder) and Pause/Resume; routines with an
  on/off switch and Run now; the app accounts it uses with their status (a broken one links to
  Connections); what it asks you first; the rules it follows now (from the live version, with a link
  to Learning); the knowledge collections it reads (choose them here).
- **Learning:** a waiting proposal first when there is one (feedback behind it, learned-rules diff,
  saved tests ticking, Approve / Discard), then one version list with Go back, saved tests, and the
  feedback inbox.

### A deployed agent: Try · Runs · Learning · Setup · Deploy

- **Try:** today's Test tab.
- **Runs:** today's Activity, with ratings.
- **Learning:** the same as an AI employee's. Today's Versions (plan versions) and Changes (build and
  learned versions) become one list; saved tests and the feedback inbox live here.
- **Setup:** the plan (today's Overview "About"), the knowledge it reads, its tools, and — for chat
  agents — whether it remembers each of its users (today's agent Memory tab, renamed so "Memory" has
  one meaning).
- **Deploy:** unchanged.

### Knowledge, Memory, Connections

- **Knowledge:** collections on the left (each with who reads it, or "No agent reads it yet");
  the selected collection's documents, status and upload; "Try a search" with passages and their
  sources; "Company terms" (today's ontology) at the bottom.
- **Memory:** "Waiting for you" (Keep / Don't keep); "What it remembers" grouped as About you,
  People, How you like things, Your company, each with its source, Pin, Edit, Delete; side panel with
  the on/off switch, never-remember topics, export, delete everything, and "Kept somewhere else"
  (documents → Knowledge; corrections to an AI employee → its Learning; a chat agent's per-user memory →
  its Setup).
- **Connections:** "Needs attention" (expired sign-ins, with Reconnect — the only place to
  reconnect), app accounts with who uses each, website logins (moved from Browser), "Connect an app".

### Usage and Settings

Usage keeps its content in the new look. Settings: profile, time zone (the one time zone for every
agent), and a "For developers" section with model tokens and the gateway snippets.

## Goals, non-goals, anti-goals

- Goals: the two above; every stage ships working and reviewed on its own; light and dark; phone
  width; no serious or critical axe violations.
- Non-goals: new capabilities beyond Level 7; teams and multi-user workspaces; a real
  notifications system; changing how the builder, approvals, memory or learning behave.
- Anti-goals: a second copy of any list or action "for convenience"; example names from the
  prototype in product code; a Delegate that quietly keeps a browsable history.

## Constraints

- Next.js 16 / React 19 in `apps/studio` (read `apps/studio/AGENTS.md`); Tailwind 4; `next-themes`
  class on `<html>`. Fonts are bundled with `next/font/local` (the landing page's
  `components/landing/fonts.ts`; all OFL), replacing Geist.
- The Studio's existing token names in `app/globals.css` (`--primary`, `--background`, `--surface`,
  `--text`, `--muted`, …) are re-pointed to the new palette so existing components re-skin; new tokens
  (deep ink, saffron, jade) are added. The landing page keeps its scoped stylesheet.
- Naming (CLAUDE.md): "Zerolag" in user-facing text; entry screens say "AI employees"; the agent
  workspace and Agents list say "agent". "Delegate" replaces "Assistant" in user-facing text only;
  code, routes under `/api/assistant`, tables and the `assistant` package keep their names. CLAUDE.md
  and the capability levels doc get the new name.
- Tool results stay untrusted; nothing in the redesign changes the trust rules (memory learned from
  outside data stays waiting).
- Studio checks: `scripts/check ui` each stage; `scripts/check` where the API changes. Any builder or
  Assistant prompt change runs the builder evals.

## Approaches

- **A. Four stages (chosen).** Each merges working before the next is planned. Lower risk, reviewable,
  the person sees progress.
- B. Everything in one branch. One review at the end; every page changes at once; rejected as too
  risky.
- (Considered in conversation and rejected: folding Delegate into Home — a running task and the
  morning briefing would fight for one screen.)

### The stages

1. **Look and shell.** Tokens and fonts across the Studio; the new sidebar, drawer and ⌘K palette;
   Home as the briefing (with the new `GET /api/home`); remove the notifications bell, the sidebar
   employee list and "New agent", the Templates page (templates move to New agent's box in stage 3;
   until then `/templates` redirects to `/agents/new`, which keeps today's builder start); redirects;
   sign-in and sign-up in the new look (the prototype's split screen). Browser stays reachable by URL
   until stage 4.
2. **Delegate.** The Delegate page over the existing Assistant API; the thread list goes; Home
   receipts; per-task spend; numbered sources in results.
3. **Agents.** New agent with templates; the AI employee's Work/Role/Learning; the deployed agent's
   five tabs; "Always allowed" moves to Approvals.
4. **Library.** Knowledge, Memory and Connections pages; website logins move from Browser to
   Connections; `/browser` redirects; Settings tidied; onboarding loses its template step.

## Backend additions

- `GET /api/home` (stage 1): the counts and rows for "Needs you", the team status line, this week's
  numbers and the "Since yesterday" feed, for the signed-in owner only. Sources: pending approvals,
  waiting improvements, connections needing reauth, waiting memories, employee status, assistant/
  employee jobs, agent changes and versions, decided approvals.
- Per-task spend (stage 2): `usage_events` has no job link today; add a nullable `job_id` set by the
  gateway when the model token belongs to an Assistant/employee job, and expose a job's spend.
- Numbered sources (stage 2): the final answer carries its sources (tool results the answer used).
  This is a prompt and tool-schema change, so the builder evals run.
- Delegate receipts in Home's feed (stage 2): derived from finished Assistant jobs; no new table if
  the feed can read jobs directly.

## Calls made after the builder check (the writer's, not the user's)

- **No new capabilities from prototype controls.** These are dropped: "Attach" and the "Apps · 6" picker on
  the Delegate box, "Attach" on New agent, "Continue with Google/GitHub" and "Forgot it?" on sign-in,
  "Email it to me" and "Save to Drive" on a Delegate result (Copy stays), and "Checked against your
  request".
- **Memory keeps today's data.** Groups map the stored kinds (`preference` → How you like things,
  `person` → People, `fact` → Facts, `correction` → Corrections). "Never remember" stays today's
  single "Include sensitive topics" switch.
- **An employee's knowledge is part of its versioned plan.** Role lists the collections it reads,
  read-only, with "Change" opening the builder (like "Change its role"). A deployed agent's Setup
  keeps today's per-agent switches.
- **The approval card's reason** is a plain sentence by action type ("Sending email waits for your
  OK") plus a link to the agent's Role. No new data is recorded.
- **One version list:** agent versions (`AgentVersion.number`) are the "vN" everywhere and what Go back
  uses; unbuilt or unapproved plan drafts are not listed; "Rebuild on the latest template" moves to
  Setup.
- **Numbered sources** come from the shared `final_answer` schema, so AI employees' answers get them
  too. Tested with unit tests and an opt-in live test; the builder evals don't cover this prompt.
- **Per-task spend** uses the existing `assistant_jobs.spent_usd`; no `usage_events.job_id` migration.
- **A Delegate task's OK** stays off the Approvals list but is never silent: Home's "Needs you" gets a
  row ("Delegate is waiting for your OK" → Delegate) and the sidebar dot turns amber. The Delegate
  identity's "Always allowed" joins the one list in Approvals, and that list moves to Approvals in
  stage 2 (not 3) so it is never unreachable.
- **Private tasks stay:** today's private option (no memory read or saved) becomes a small "Private"
  toggle under the Delegate box.

- **Replies stay in the task (user's decision, 2026-12-12).** A Delegate task is one thread: a
  clarifying question shows as a card the person answers in place, and after the result an "Ask for a
  change" box sends a follow-up into the same task. "New task" starts a new thread and clears the page.
  A task's spend is the sum of its jobs.

## Left to the builder

- Component structure, file names, how the palette is built, whether Home's numbers come from one
  endpoint or a few, and the exact feed event types, within the rules above.
- Exact copy for empty and error states, in the prototype's voice (plain sentences).
- How "running and unseen" Delegate tasks are detected from existing thread and job state.
- Test updates: e2e specs that assert the old sidebar, Home or tabs are rewritten with the stage that
  changes them (including the stale `shell.spec.ts` sidebar-order test).
