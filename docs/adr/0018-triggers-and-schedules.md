# 0018. Triggers and schedules

- Status: accepted
- Date: 2026-11-25
- Issue: [#240](https://github.com/Sarathi-Inc/agent-builder/issues/240)

## Context

Every run so far starts because someone, or something, asks for it: the REST API, the builder UI, MCP or A2A. Phase 14 adds agents that **start themselves**: on a schedule, or when an email arrives (#241, #242).

Phase 14 was accepted on 2026-11-25 with three decisions already made:
- **A triggered run runs as the person who set the trigger up.** Each firing rechecks that they may still run the agent; if they can't, the trigger pauses.
- **The Gmail trigger polls,** every 5 minutes by default. Push would need Google Pub/Sub, which isn't self-hosted.
- **Runs are read from the database** (#239, merged), so run workers can scale to zero. Most of the time, nothing a trigger starts is running.

What the platform already has, and this builds on:
- **Admission** happens in the gateway (`Runs.create`): permission, the agent's release, connection bindings, credit, the plan's limits, the tenant's active runs, and the run's idempotency key.
- **A run's authorization is rechecked without a token** (#141, `Reauthorizer`): the person must still be a member (not removed by an owner or admin), and its API key and connections must still be usable. **Roles aren't rechecked:** they come only from the sign-in token, and the platform never learns of a role change in the identity provider.
- **Temporal** is already in every deployment, with workers scaled by KEDA on queue backlog (ADR 0017 §4).

### Facts checked on 2026-11-25

- **Temporal Schedules** (server 1.32.2 in the stack; Python SDK 1.36.0):
  - **When:** a schedule's spec is cron expressions, calendars or intervals, with a time zone by IANA name, optional jitter, and start and end times.
  - **Overlap policies:** `SKIP`, `BUFFER_ONE`, `BUFFER_ALL`, `CANCEL_OTHER`, `TERMINATE_OTHER` and `ALLOW_ALL`. They apply to the workflow the schedule starts.
  - **Catch-up and pausing:** `catchup_window` decides how far back missed actions are still taken after an outage; when unset, the server's default is a year. `pause_on_failure` pauses the schedule when the workflow it started fails. A schedule can be paused with a note, triggered by hand, and described with its next action times.
  - **Workflow IDs:** a schedule starts its workflow with the action's workflow ID plus the scheduled time appended, so each firing's ID is unique and stable.
- **Gmail API:**
  - **Changes since a point:** `users.history.list`, from a `startHistoryId`, lists what changed since then. A history ID stays valid for at least about a week; an older one answers 404, and the client must resync.
  - **Searching:** `users.messages.list` takes a search query (`q`) such as `label:support is:unread`.
  - **Push** (`users.watch`) needs a Google Cloud Pub/Sub topic. That's why we poll.

## Decision

### 1. A spec declares its triggers; a person turns one on

- **The spec gets a `triggers` section.** Each trigger has a name, a kind (`schedule` or `gmail`), the kind's settings, and an **input mapping**: how a firing becomes the run's input, as constants and references to what the firing provides. Validation checks the mapped input against the contract, as for a run. The triggers are part of the version, so they're reviewed when it's published and pinned in its signed package (ADR 0010).

  ```yaml
  triggers:
    weekday-digest:
      schedule: { cron: "0 9 * * 1-5", timezone: "Asia/Kolkata" }
      input: { region: { const: "south" }, since: { ref: trigger.previous_at } }
      overlap: skip
    support-inbox:
      gmail: { connector: gmail, query: "label:support is:unread", every_minutes: 5 }
      input: { message: { ref: trigger.message } }
  ```

- **Declared isn't running.** A trigger fires only after a person **turns it on** for the agent: `POST /v1/agents/{id}/triggers/{name}/enable`. That person becomes its **owner**, and its runs run as them. A trigger belongs to the agent, not to one version; §8 covers releases.
- **Turning one on needs** the `run` permission on the agent, and a new permission, **`triggers`**, held by `owner`, `admin` and `operator` by default. A member can run an agent, but can't make it run on its own every five minutes. The owner's connections must be bound for the agent's connectors (as for a run), and a Gmail trigger's connector must be bound to a connection the owner may use.

### 2. Who a triggered run runs as, and how that's rechecked

- **The owner, rechecked at every firing,** with what #141 can check without a token:
  - the owner is still a member of the tenant;
  - the agent's connections, and the trigger's own, are still usable;
  - the tenant is active, has credit, and is under its plan's limits and its active-run limit.
- **Roles can't be rechecked without a token,** so the trigger records the roles that allowed it when it was turned on, and trusts them for a bounded time: **an authorization that lasts 30 days** (a tenant setting), **renewed** whenever its owner turns it on again, resumes it, or edits it while signed in. When it lapses, the trigger pauses ("its owner's authorization needs renewing") until the owner renews it. An admin can pause any trigger, or delete it, at any time.
- **If the owner is removed,** their triggers pause at the next firing, and an admin can hand a trigger to someone else: that person turns it on again, and becomes the owner.
- **Each run's context** says it came from a trigger (`channel: trigger`, and the trigger's ID), so runs, traces, the ledger and webhooks show it. Its approvals are decided by approvers as usual.

### 3. Firing: Temporal Schedules, admitted by the gateway's own code

- **Each trigger that's on has a Temporal Schedule.** It starts a short **`TriggerFiring`** workflow on its own queue, `triggers`. The firing's activity:
  1. loads the trigger and checks it is still on;
  2. rechecks the owner (§2);
  3. admits the run **through the same admission code as the gateway:** release, bindings, credit, plan, active runs;
  4. records the firing's outcome.
- **That code runs in a triggers worker in the gateway's package** (`agent-gateway triggers`; in the chart, its own Deployment and OpenBao role). Admission stays in one place, and isn't duplicated in the workers. The worker scales on the `triggers` queue's backlog, to zero between firings.
- **A firing starts at most one run.** Its idempotency key is `trigger:{trigger id}:{scheduled time}`, so a retried activity, or a firing replayed after an outage, joins the same run. Temporal's own workflow ID for the firing is unique per scheduled time too.

### 4. Schedules

- **When it fires:** a cron expression (five fields), with an IANA time zone, defaulting to UTC. The input can use `trigger.scheduled_at` and `trigger.previous_at` (the last firing's scheduled time).
- **At most once a minute.** A tenant's plan can raise that limit, or cap its number of triggers that are on.
- **Overlap:** `skip` by default, so a firing whose previous run is still going starts nothing, and that's recorded. Also `buffer_one` (one waits) and `allow_all`. The cancelling and terminating policies aren't offered: a run is cancelled by people, not by its own next firing.
- **Catch-up after an outage:** firings missed by up to **10 minutes** are still taken; older ones are skipped and recorded as missed. The window is a trigger setting, up to a day. Temporal's default of a year isn't used: a backlog of stale runs is worse than a gap.

### 5. Gmail: polling from a saved position

- **A Gmail trigger is a schedule that polls,** every `every_minutes` (5 by default, at least 1). A poll lists new messages through the **connector's own action** (the vetted piece, in the agent's package and sandbox, with its egress allow-list), with the owner's Gmail connection. The poll isn't a run: it's a platform step of the firing, metered as a connector call, and not charged as a run.
- **The saved position** is Gmail's history ID, kept in the trigger's state:
  - **Turning a trigger on** starts from now; it doesn't backfill old mail.
  - **A position Gmail no longer knows** (404) starts again from now, and the gap is recorded, so nothing is silently skipped.
- **One run per new message** that matches the query, keyed by message ID: `trigger:{trigger id}:{message id}`. A message is never run twice, even if two polls see it. A poll takes at most 20 messages (a setting); the rest wait for the next poll. The run gets the message's ID, sender, subject, date, snippet and labels. The body and attachments are fetched by the agent's own steps (#244 for attachments), so the trigger never holds them.

### 6. Failures and pausing

- **A firing that starts nothing** isn't a failure in itself. Its reason is recorded and shown: skipped by overlap, missed by catch-up, the tenant out of credit, the plan's limit.
- **Repeated failures pause a trigger.** After **3 consecutive failures** (a setting), the trigger pauses with its reason, and its owner and the tenant's admins are told: a `trigger.paused` webhook event, and the UI. A failure is any of: a firing refused by a recheck (§2); a run that ends `failed`; or a poll Gmail refuses (for example, a connection that needs reauthorization). A succeeded run resets the count.
- **Resuming is explicit** (`POST …/resume`). A trigger never resumes on its own.

### 7. Seeing and controlling triggers

- **The API:**
  - `GET /v1/triggers` lists the tenant's triggers: owners see theirs, and admins and operators see all. Each shows its state (on, paused and why), owner, next firings, last firings and their outcomes, and when its authorization lapses.
  - `POST /v1/agents/{id}/triggers/{name}/enable`, `/pause`, `/resume` and `/fire`. `/fire` runs it now, once, through the same path.
  - `DELETE` turns a trigger off and removes its schedule.
- **The UI** shows them on the agent's page.
- **Audit and webhooks:** turning a trigger on, pausing, resuming, renewing and deleting are audit events, and `trigger.paused` is also a webhook event.
- **Traces:** every firing is traced, linked to the run it started.
- **Tenant deletion** removes a tenant's schedules with its triggers.

### 8. Triggers follow the release

- **A trigger fires the version new runs get:** the stable release, or a canary's share (#37), exactly as a run started by hand would.
- **When the release changes,** each trigger that's on is checked against the new stable version:
  - **unchanged:** it carries on;
  - **changed** (settings or input mapping): it's updated, and the change is recorded;
  - **no longer declared:** it pauses ("not in version X").
- **Rolling back** does the same with the version rolled back to. Nothing is turned on by a release: only people turn triggers on.

### 9. Limits and cost

- **Every run a trigger starts is an ordinary run.** It's charged, counted against the plan and the active-run limit, and bounded by the spec's limits.
- **A Gmail poll is metered as a connector call** on the tenant. It isn't charged as a run.
- **Capped per plan:** the number of triggers that are on, and the shortest interval. The defaults are 50 triggers and 1 minute.

## Consequences

- Agents can do useful work with nobody clicking Run, and stay accountable: every triggered run has a person behind it, who can be removed, and whose authorization lapses if not renewed.
- **New pieces:** a `triggers` section in the spec, a `triggers` table (state, owner, authorization, saved position, failure count), a triggers worker, and the `triggers` permission.
- Admission is reused, not copied. The cost is that the gateway's package now also runs as a Temporal worker, in its own Deployment.
- Roles changed in the identity provider take up to the authorization's 30 days to reach a trigger. Removal from the tenant takes effect at the next firing.
- Polling means up to `every_minutes` of delay, and a little constant load: one Gmail call per poll, in the agent's sandbox.

## Rejected alternatives

- **Triggers running as a service API key per tenant.** Simpler, but nobody would be accountable for a trigger, and a key outlives the person who made it. Rejected when Phase 14 was accepted.
- **Gmail push through Pub/Sub.** Faster, but it needs Google Cloud Pub/Sub, which isn't self-hosted.
- **Triggers defined only through the API, not in the spec.** Then what a trigger feeds a run wouldn't be reviewed at publish, or pinned in the signed package.
- **Firings calling the gateway's REST API over HTTP.** Needs an internal credential and another network path. Running the gateway's own admission code in a worker is simpler, and as strict.
- **Temporal's own `pause_on_failure`.** It sees only the short firing workflow, not the run that firing starts, or a refused recheck, so we count failures ourselves.
- **Cron in the operating system, or a separate scheduler.** Temporal is already here, durable, and HA. A second scheduler would be one more thing to run and secure.

## Review questions

1. **Who may turn triggers on:** `owner`, `admin` and `operator` by default, through the new `triggers` permission. Should `publisher` too?
2. **The authorization's 30 days:** shorter (7) or longer (90)? It's a tenant setting either way.
3. **Overlap default `skip`, catch-up 10 minutes, pause after 3 failures:** right defaults?
4. **Gmail:** 5 minutes, at most 20 messages a poll, starting from now with no backfill. Right?
5. **The triggers worker in the gateway's package,** in its own Deployment. Acceptable, or would you rather it were a separate service?

## Amendment (2026-11-25, #242): what a Gmail trigger matches on

§5 said a Gmail trigger takes a `query` in Gmail's search syntax (`label:support is:unread`). The vetted Gmail piece doesn't take raw queries. Its search builds them from structured fields, so that nothing it's given can reshape them. The poll runs only the piece's own actions, so a trigger matches on what they give:

- **`labels`:** label IDs a new message must all carry (`INBOX` by default; `UNREAD`; a label's own ID). They come with each history record, so this costs no extra call.
- **`from_contains` and `subject_contains`:** case-insensitive text in the sender and the subject, checked against the message the poll fetches anyway.

The poll runs on the tenant's run workers, where connection secrets and sandboxes are. It uses `profile.get` (from now), `history.list` (since the saved position) and `messages.get`, added to the Gmail catalog entry as read-only actions with conformance cases.

The firing doesn't wait for the runs a poll starts. A run waiting days for an approval mustn't stop the inbox being read. Instead, each poll first records how the previous polls' runs ended, so failures still count.
