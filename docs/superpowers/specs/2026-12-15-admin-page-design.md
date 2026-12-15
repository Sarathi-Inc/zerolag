# Admin page: invites, admins, limits, disabled accounts

Date: 2026-12-15. Status: draft for the owner's approval.

Owner's values for the hosted install: `ZEROLAG_ADMIN_EMAILS=aankit@sarathi.ai`,
`ZEROLAG_ADMIN_CONTACT_EMAIL=aankit@sarathi.ai`.

## Why

Giving someone access today means editing `ZEROLAG_SIGNUP_EMAILS` in Coolify and restarting,
and on Coolify a restart rebuilds both images (about 9 minutes of downtime). The owner wants to
run the hosted Zerolag from inside the app: invite people, make other admins, set how much each
person may spend, and switch an account off, all taking effect at once with no restart.

When someone hits a spending limit, they should see when it renews, and who to contact.

## Goals

- An **Admin** page in the Studio, visible only to admins.
- **Invites** kept in the database: add or remove an email; sign-up checks the database.
- **Admins**: founding admins come from a setting; any admin can make or unmake other admins.
- **Limits per user**: a daily and a monthly spending limit, each editable by an admin, each
  falling back to a default when unset.
- **Disable account**: an admin can switch a user off: signed out, can't sign in, and nothing
  of theirs spends (builder, Delegate, deployed agents, AI employees).
- **Limit messages** say when the limit renews and give the admin contact email.

## Non-goals

- Sending invite emails (SMTP code exists, but no mail server is set on the hosted install).
  The invited person is told out of band and signs up at the usual address.
- Teams, organisations, roles beyond admin / not admin.
- Changing the agents' share (60%, one setting for everyone) per user.
- Deleting accounts or their data.
- An audit log of admin actions (the plain `updated_at`/who fields are enough for now).

## Anti-goals

- An admin locking out the owner: founding admins can't be demoted or disabled from the app.
- Leaking the admin's email to the public: the contact line appears only in the Studio, never
  in a reply a deployed agent sends to its own users (see "Limit messages").
- A restart being needed for any change made on the page.
- Breaking local use: with no founding admins and no invites set, sign-up stays open as today.

## How it works today (relevant parts)

- Sign-up: `accounts/service.py:signup` calls `Settings.signup_allowed`, which reads the
  comma-separated `ZEROLAG_SIGNUP_EMAILS`; blank means anyone may sign up.
- No admin concept exists; every user is equal.
- Spend: `proxy/limits.py`. Model calls (priced from `config/models.yaml`, tokens incl. cache,
  times the provider fee multiplier) and paid tool calls both land as `cost_usd` rows
  (`UsageEvent`, `ToolEvent`). `spent_today` sums them since 00:00 UTC. `effective_cap` is
  `users.daily_cap_usd` or `ZEROLAG_DEFAULT_DAILY_CAP_USD` ($20). Deployed agents and AI
  employees may use only `agent_share_of_cap` (60%) of it. `spend_refusal` returns the sentence.
- `cap_sentence` / `agent_cap_sentence` are also used by `knowledge/jobs.py`, and
  `employees/routines.py:_SPEND_LIMITS` matches on the sentences' text before the `$`, so a
  wording change must keep that match working (or move it to a code, see builder notes).

## Approaches

Who is an admin:

1. **Setting only** (`ZEROLAG_ADMIN_EMAILS`): simplest, but making an admin needs a restart.
2. **Flag on the account only**: flexible, but the first admin has no way in.
3. **Both (chosen)**: the setting names founding admins, who are always admins and can't be
   demoted or disabled in the app; a `users.is_admin` flag lets admins promote others from the
   page. The owner picked the setting first, then asked that admins can make new admins.

Where invites live: a new `invites` table (chosen) rather than a flag on users, because an
invite exists before the account does.

## Design

### Data (one migration)

- `invites`: `email` (normalised, unique), `invited_by` (user id, nullable), `created_at`,
  `removed_at` (null = active). Removing an invite sets `removed_at` rather than deleting
  the row. Migrations don't read app settings, so at startup the API inserts any
  `ZEROLAG_SIGNUP_EMAILS` address that has **no row at all**; a removed invite keeps its row,
  so a restart never brings it back (*my call*, from the builder check). Re-inviting clears
  `removed_at`. After that the setting is only a seed; the page is the
  source of truth.
- `users`: add `is_admin` (bool, default false), `disabled_at` (timestamp, null = active),
  `monthly_cap_usd` (numeric, null = default). `daily_cap_usd` already exists.

### Settings

- `ZEROLAG_ADMIN_EMAILS`: comma-separated founding admins.
- `ZEROLAG_DEFAULT_MONTHLY_CAP_USD`: default monthly limit; blank = no monthly limit
  (*my call*: nothing changes for anyone until the owner sets it).
- `ZEROLAG_ADMIN_CONTACT_EMAIL`: shown in limit and disabled messages; when blank, the first
  founding admin; when both blank, the contact line is left out.
- `ZEROLAG_SIGNUP_EMAILS` stays, as the seed for `invites`.

### Sign-up rule

Sign-up is allowed when the email is in `invites` **or** is a founding admin. If the
`invites` table is empty, there are no founding admins, and `ZEROLAG_SIGNUP_EMAILS` is blank,
sign-up is open (local use, as today). Removing an invite does not affect an existing account.

### Admin rights

`is_admin(user) = user.is_admin or user.email in ZEROLAG_ADMIN_EMAILS`. A `require_admin`
dependency returns 403 otherwise.
**Only founding admins may change spending limits** (owner's decision 2026-12-15): all spend
runs on the owner's provider keys. Promoted admins can invite, promote/demote other promoted
admins, and disable or enable non-founding users, but `daily_cap_usd` / `monthly_cap_usd` in
`PATCH /users/{id}` return 403 for them, and the page shows limits read-only to them.
`GET /api/auth/me` also carries `is_founding_admin`. `GET /api/auth/me` gains `is_admin` so the Studio can show
the page. Admins may not change their own admin status or disable themselves; nobody may
demote or disable a founding admin.

### Limits

- Daily: as today, resets 00:00 UTC.
- Monthly (new): spend since 00:00 UTC on the 1st of the month, model plus tool, all purposes.
- `spend_refusal` checks daily, then monthly, then the agents' share (*my call*: the 60% share
  stays daily-only).
- The `/api/usage` view (Studio Usage page) shows both limits and spend against each.

### Limit messages

Two forms of each refusal:

- **Studio form** (builder, Delegate, Studio pages): "You've reached your daily spending limit
  of $20.00. It renews at 00:00 UTC on 16 Dec (in 3 h 12 m). To raise it, contact
  aankit@sarathi.ai." Monthly: "…renews on 1 Jan at 00:00 UTC…". The Studio may show the time
  in the user's timezone too.
- **Public form**: every refusal the model or tool gateway returns, whatever the token's
  purpose (agent, employee, dev, Delegate, preview, knowledge, …): the same sentence without
  the contact line, so the admin's email never reaches anyone outside the Studio. Only Studio
  surfaces (builder chat, Delegate page, Usage, Activity, sign-in) add the contact line, using
  the refusal's code (*my call*: safe by default for any future token purpose). The agent's owner sees the full form in the Studio (Activity, Usage).

Each refusal also carries a machine code (`daily_limit`, `monthly_limit`, `agent_share_limit`,
`account_disabled`) and `resets_at`, so callers don't parse sentences.

### Disabled accounts

- Disabling sets `disabled_at` and deletes the user's login sessions.
- Login refuses with "This account is disabled. Contact <email>."
- `current_user` refuses a disabled user (covers any session that slipped through).
- The model and tool gateways refuse every token owned by a disabled user (`account_disabled`),
  so deployed agents, AI employees, routines and knowledge jobs stop spending. Containers keep
  running; re-enabling brings everything back with no redeploy.
- Enabling clears `disabled_at`.
- The Level 8 loop (watch, improve, release, rollback) skips disabled owners, and spending-limit
  or disabled refusals are not counted as an agent's failures, so a switched-off account or a
  reached limit never triggers an improvement or a rollback (*my call*, from the builder check).

### API (all `require_admin`, under `/api/admin/*`)

- `GET /invites`, `POST /invites {email}`, `DELETE /invites/{email}`
- `GET /users`: email, created, admin (and whether founding), disabled, daily and monthly limit
  (set or default), spent today, spent this month.
- `PATCH /users/{id}`: `is_admin`, `daily_cap_usd`, `monthly_cap_usd` (number or null for
  default), `disabled`.

Errors are plain sentences, per the repo rules.

### Studio

A new **Admin** entry in Settings, shown only when `me.is_admin`, with two sections:

```
Invites                                   [ email@example.com ] [Invite]
  sirisha.pudota@…      invited 11 Dec   signed up      [Remove]
  alphacables89@…       invited 15 Dec   not yet        [Remove]

Users
  Email          Admin   Today        This month     Status    
  aankit@…       Founder $1.20/$20    $14/—          Active    
  jay@…          [ ]     $0.40/$20    $3/—           Active   [Edit limits] [Disable]
```

Editing limits: two fields (daily, monthly), each blank = default, with the default shown as
placeholder. Disable asks for confirmation in the page (no browser dialog).

## Left to the builder

- Exact page layout and component reuse within the Studio's design system.
- Whether `/api/usage` or `/api/auth/me` carries the monthly figures.
- How `employees/routines.py` recognises limit refusals after the wording change (prefer the
  new code over text matching).
- Test layout; `scripts/check` must pass.

## Rollout

Merge, deploy to Coolify, then set `ZEROLAG_ADMIN_EMAILS` (and optionally the contact email
and monthly default) in Coolify before the deploy so the restart picks them up. The existing
5 invites seed in automatically.
