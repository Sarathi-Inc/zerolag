# Admin Page Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** An Admin page in the Studio where admins invite people, make admins, set daily and monthly spending limits, and disable accounts, all without a restart; limit messages say when they renew and who to contact.

**Architecture:** Invites, admin flags, monthly limits and disabled state live in Postgres (one migration). A new `accounts/admin.py` holds the admin rules and `accounts/invites.py` the sign-up rule and seed; `proxy/limits.py` returns a structured `Refusal` (code, public sentence, renewal time) that every gateway and job uses, and Studio-facing paths add the contact line. `/api/admin/*` routes serve a new Studio page under Settings.

**Tech Stack:** FastAPI, SQLAlchemy async, Alembic, Postgres; Next.js Studio (vitest).

**Spec:** `docs/superpowers/specs/2026-12-15-admin-page-design.md`

## Global Constraints

- New settings: `ZEROLAG_ADMIN_EMAILS` (comma-separated founding admins), `ZEROLAG_DEFAULT_MONTHLY_CAP_USD` (blank = no monthly limit), `ZEROLAG_ADMIN_CONTACT_EMAIL` (blank = first founding admin; both blank = no contact line). `ZEROLAG_SIGNUP_EMAILS` stays, only as the invite seed.
- Hosted values (set in Coolify before deploy, not in code): `ZEROLAG_ADMIN_EMAILS=aankit@sarathi.ai`, `ZEROLAG_ADMIN_CONTACT_EMAIL=aankit@sarathi.ai`.
- Only founding admins may change spending limits. Nobody may demote or disable a founding admin; nobody may change their own admin status or disable themselves.
- The admin contact email never appears in anything the model or tool gateway returns (any token purpose); only Studio surfaces (builder chat, Delegate, Usage page, sign-in) add it.
- Daily limit renews 00:00 UTC; monthly limit renews 00:00 UTC on the 1st. The 60% agents' share stays daily-only.
- Removing an invite never affects an existing account; a restart never brings a removed invite back.
- Local use stays open: no invites ever, no founding admins, blank `ZEROLAG_SIGNUP_EMAILS` → anyone may sign up.
- "Zerolag" in user-facing text; errors are plain sentences; a request's writes commit before the response (`Db` dependency); Conventional Commits ending with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- `scripts/check` passes at the end of every task that touches its half (`scripts/check py` / `scripts/check ui`).

## Review Focus

- **Email case and spaces** in invites, admin list and sign-up (`" Jay@Chittanshai.com "`): treat as the same address everywhere (`normalize_email`). Test in Task 2.
- **A disabled user's existing session cookie**: the next request is 401, not a working page. Test in Task 3.
- **Limit set to 0 / lower than today's spend**: refused immediately with the renewal sentence, not an error. Test in Task 4.
- **Month boundary**: spend on the last day of last month doesn't count toward this month. Test in Task 4.
- **A promoted admin sending limit fields alongside allowed fields** in one PATCH: whole request refused (403), nothing applied. Test in Task 6.

---

### Task 1: Data, settings and admin rules

**Files:**
- Create: `services/zerolag/migrations/versions/0039_admin.py`
- Create: `services/zerolag/zerolag/accounts/admin.py`
- Modify: `services/zerolag/zerolag/accounts/models.py` (User columns, new `Invite`)
- Modify: `services/zerolag/zerolag/config.py` (three settings, remove `signup_allowed`'s use later in Task 2)
- Test: `services/zerolag/tests/test_admin_rules.py`, `services/zerolag/tests/test_config.py`

**Interfaces:**
- Produces:
  - `User.is_admin: bool` (default false), `User.disabled_at: datetime | None`, `User.monthly_cap_usd: Decimal | None` (`Numeric(12, 6)`).
  - `Invite` table `invites`: `email: str` (primary key, normalised), `invited_by: str | None` (FK users.id, `ondelete="SET NULL"`), `created_at`, `removed_at: datetime | None`.
  - `Settings.admin_emails: str = ""`, `Settings.default_monthly_cap_usd: Decimal | None = None` (blank env string → None), `Settings.admin_contact_email: str = ""`.
  - `Settings.founding_admins() -> set[str]` (normalised, blanks dropped), `Settings.contact_email() -> str | None`.
  - In `accounts/admin.py`: `is_founding_admin(user: User, settings: Settings) -> bool`, `is_admin(user: User, settings: Settings) -> bool`.

- [ ] **Step 1: Write the failing tests**

```python
def test_founding_admins_are_normalised():
    s = Settings(admin_emails=" Aankit@Sarathi.ai , ,b@x.io")
    assert s.founding_admins() == {"aankit@sarathi.ai", "b@x.io"}

def test_contact_email_falls_back_to_first_founding_admin():
    assert Settings(admin_emails="a@x.io,b@x.io").contact_email() == "a@x.io"
    assert Settings(admin_emails="a@x.io", admin_contact_email="c@x.io").contact_email() == "c@x.io"
    assert Settings().contact_email() is None

def test_blank_monthly_default_is_none(monkeypatch):
    monkeypatch.setenv("ZEROLAG_DEFAULT_MONTHLY_CAP_USD", "")
    assert Settings().default_monthly_cap_usd is None

def test_is_admin_by_flag_or_setting():
    s = Settings(admin_emails="boss@x.io")
    assert is_founding_admin(User(email="boss@x.io"), s) and is_admin(User(email="boss@x.io"), s)
    assert is_admin(User(email="p@x.io", is_admin=True), s)
    assert not is_founding_admin(User(email="p@x.io", is_admin=True), s)
    assert not is_admin(User(email="n@x.io", is_admin=False), s)
```

(First-order `contact_email` = first in the setting's written order, not set order.)

- [ ] **Step 2: Run** `cd services/zerolag && uv run pytest tests/test_admin_rules.py tests/test_config.py -v` — expect FAIL (missing names).
- [ ] **Step 3: Implement** the model columns, `Invite`, settings and helpers; migration `0039` (`down_revision = "0038"`) adds the three `users` columns (`is_admin` with `server_default=false()`) and creates `invites`; downgrade drops them.
- [ ] **Step 4: Run** the tests plus `uv run alembic upgrade head` against `zerolag_test` — PASS.
- [ ] **Step 5: Commit** `feat(accounts): admin flags, invites table and admin settings`.

---

### Task 2: Invites in the database

**Files:**
- Create: `services/zerolag/zerolag/accounts/invites.py`
- Modify: `services/zerolag/zerolag/accounts/service.py:41-50` (signup uses the DB rule)
- Modify: `services/zerolag/zerolag/config.py` (delete `signup_allowed`)
- Modify: `services/zerolag/zerolag/app.py` (`_lifespan` calls the seed before jobs start)
- Test: `services/zerolag/tests/test_invites.py`; update `tests/test_auth.py` / `tests/test_config.py` uses of `signup_allowed`

**Interfaces:**
- Consumes: `Invite`, `Settings.founding_admins()`, `normalize_email`.
- Produces:
  - `async def signup_allowed(db: AsyncSession, settings: Settings, email: str) -> bool` — founding admin → True; active invite (`removed_at is None`) → True; otherwise open only if `invites` has no rows at all, `founding_admins()` is empty and `signup_emails` is blank.
  - `async def seed_invites(db: AsyncSession, settings: Settings) -> int` — inserts each `signup_emails` address that has no row (`ON CONFLICT DO NOTHING`), returns count added.
  - `async def add_invite(db, email: str, by: User) -> Invite` (re-invite clears `removed_at`; active one returned as is), `async def remove_invite(db, email: str) -> bool` (sets `removed_at`; False if no active invite), `async def list_invites(db) -> list[dict]` (active only: `email`, `invited_at`, `invited_by` email or None, `signed_up` bool).

- [ ] **Step 1: Write the failing tests**

```python
async def test_invited_email_may_sign_up_any_case(client, db): # seed invite "jay@x.io"
    r = await client.post("/api/auth/signup", json={"email": " Jay@X.io ", "password": PW})
    assert r.status_code == 201

async def test_uninvited_refused_once_any_invite_exists(client, db):  # invite a@x.io only
    r = await client.post("/api/auth/signup", json={"email": "b@x.io", "password": PW})
    assert r.status_code == 403 and r.json()["detail"] == "Sign-up is by invitation only."

async def test_open_when_nothing_configured(client):  # empty table, blank settings
    assert (await client.post("/api/auth/signup", json={"email": "any@x.io", "password": PW})).status_code == 201

async def test_founding_admin_may_sign_up_without_invite(...)  # settings admin_emails="boss@x.io"

async def test_seed_adds_missing_and_skips_removed(db, settings):
    # settings.signup_emails = "a@x.io,b@x.io"; b@x.io has a removed row
    assert await seed_invites(db, settings) == 1
    assert await seed_invites(db, settings) == 0
    assert not await signup_allowed(db, settings, "b@x.io")

async def test_removing_invite_keeps_existing_account(...)  # sign up, remove invite, login still 200
```

- [ ] **Step 2: Run** `uv run pytest tests/test_invites.py -v` — FAIL.
- [ ] **Step 3: Implement** `accounts/invites.py`, switch `service.signup` to `await invites.signup_allowed(...)`, delete `Settings.signup_allowed`, call `seed_invites` in `_lifespan` (own session, commit) before `_start_jobs`.
- [ ] **Step 4: Run** `uv run pytest tests/test_invites.py tests/test_auth.py tests/test_config.py -v` — PASS.
- [ ] **Step 5: Commit** `feat(accounts): invites live in the database`.

---

### Task 3: Disabled accounts

**Files:**
- Modify: `services/zerolag/zerolag/accounts/service.py` (login, `user_for_token`, new `end_sessions`)
- Modify: `services/zerolag/zerolag/accounts/routes.py` (login 403 sentence; `_me` new fields)
- Test: `services/zerolag/tests/test_disabled_accounts.py`

**Interfaces:**
- Consumes: `User.disabled_at`, `Settings.contact_email()`, `is_admin`, `is_founding_admin`.
- Produces:
  - `class AccountDisabled(Exception)` in `accounts/service.py`; `login` raises it after a correct password when `disabled_at` is set (counted as a failed attempt: no).
  - `async def end_sessions(db: AsyncSession, user_id: str) -> None` (deletes all `LoginSession` rows).
  - `user_for_token` returns None for a disabled user.
  - `def disabled_sentence(settings: Settings) -> str` in `accounts/admin.py`: `"This account is disabled."` plus `" Contact {email}."` when `contact_email()` is set.
  - `GET /api/auth/me` adds `is_admin: bool`, `is_founding_admin: bool`, `monthly_cap_usd: str | None` (effective, `"300.00"` or null when no monthly limit).

- [ ] **Step 1: Write the failing tests**

```python
async def test_disabled_login_refused_with_contact(client, db, settings):  # admin_emails="boss@x.io"
    r = await client.post("/api/auth/login", json={"email": "u@x.io", "password": PW})
    assert r.status_code == 403
    assert r.json()["detail"] == "This account is disabled. Contact boss@x.io."

async def test_existing_cookie_stops_working(client, db):  # signed in, then disabled_at set
    assert (await client.get("/api/auth/me")).status_code == 401

async def test_me_reports_admin_flags(client, ...):  # founding user
    body = (await client.get("/api/auth/me")).json()
    assert body["is_admin"] is True and body["is_founding_admin"] is True
    assert body["monthly_cap_usd"] is None
```

- [ ] **Step 2: Run** `uv run pytest tests/test_disabled_accounts.py -v` — FAIL.
- [ ] **Step 3: Implement** as listed.
- [ ] **Step 4: Run** `uv run pytest tests/test_disabled_accounts.py tests/test_auth.py -v` — PASS.
- [ ] **Step 5: Commit** `feat(accounts): disabled accounts can't sign in`.

---

### Task 4: Limits with renewal times, monthly limit and refusal codes

**Files:**
- Modify: `services/zerolag/zerolag/proxy/limits.py`
- Modify: `services/zerolag/zerolag/proxy/routes.py:112-118` (use `Refusal`; header)
- Modify: `services/zerolag/zerolag/tools/routes.py:218,346` (use `.sentence`)
- Modify: `services/zerolag/zerolag/browser/runs.py:687,805` (truthiness still works; check types)
- Modify: `services/zerolag/zerolag/knowledge/jobs.py:363-373` (`_cap_reached` → `limit_refusal`)
- Modify: `services/zerolag/zerolag/builder/loop.py:48,270-275` (drop `CAP_MESSAGE`; studio sentence)
- Modify: `services/zerolag/zerolag/assistant/runtime.py:298-303` (append contact when header present)
- Modify: `services/zerolag/zerolag/employees/routines.py:97,528` (use `is_limit_refusal`)
- Modify: `services/zerolag/zerolag/usage/routes.py:27-45` (monthly figures, `limit_message`)
- Test: `services/zerolag/tests/test_limits.py` (new) and existing tests asserting the old sentences (`grep -rn "resets at 00:00 UTC\|spend limit" services/zerolag/tests`)

**Interfaces:**
- Consumes: `User.monthly_cap_usd`, `User.disabled_at`, `Settings.default_monthly_cap_usd`, `Settings.contact_email()`, `disabled_sentence`.
- Produces (all in `proxy/limits.py`):
  - `@dataclass(frozen=True) class Refusal: code: Literal["daily_limit", "monthly_limit", "agent_share_limit", "account_disabled"]; sentence: str; resets_at: datetime | None`
  - `def monthly_cap(user: User, settings: Settings) -> Decimal | None`
  - `async def spent_this_month(db, owner_id: str, now: datetime) -> Decimal` (same tables as `spent_today`, from 00:00 UTC on the 1st)
  - `async def limit_refusal(db, user: User, settings: Settings, now: datetime) -> Refusal | None` — disabled, then daily, then monthly.
  - `async def spend_refusal(db, token, user, settings, now) -> Refusal | None` — `limit_refusal`, then the agents' share for `SHARE_PURPOSES`.
  - `def with_contact(sentence: str, code: str, settings: Settings) -> str` — limits add `" To raise it, contact {email}."`; `account_disabled` returns `disabled_sentence(settings)`; unchanged when no contact email.
  - `def is_limit_refusal(text: str | None) -> bool` — True for any refusal sentence (prefix match on `LIMIT_PREFIXES`).
  - `LIMIT_HEADER = "x-zerolag-limit"`: the model gateway's 429 carries the code in it (still `x-should-retry: false`); the tool gateway's refusal body carries `"code"`.
  - `cap_sentence` / `agent_cap_sentence` are replaced by the sentences below; delete them once callers move.

Exact sentences (public form; `{when}` = `00:00 UTC on 16 Dec (in 3 h 12 m)`, relative part as `"{d} d {h} h"` ≥1 day, `"{h} h {m} m"` ≥1 hour, else `"{m} m"`, minimum `1 m`):
- daily: `You've reached your daily spending limit of $20.00. It renews at {when}.`
- monthly: `You've reached your monthly spending limit of $300.00. It renews at {when}.` (`when` = the 1st of next month)
- agents' share: `Deployed agents have used their share of today's limit ($12.00). It renews at {when}.`
- disabled: `This account is disabled.`

- [ ] **Step 1: Write the failing tests**

```python
NOW = datetime(2026, 12, 15, 20, 48, tzinfo=UTC)

async def test_daily_refusal_says_when(db, user, settings):  # spend $20 today, default cap 20
    r = await limit_refusal(db, user, settings, NOW)
    assert r.code == "daily_limit"
    assert r.sentence == "You've reached your daily spending limit of $20.00. It renews at 00:00 UTC on 16 Dec (in 3 h 12 m)."
    assert r.resets_at == datetime(2026, 12, 16, tzinfo=UTC)

async def test_zero_cap_refuses_at_once(...)  # user.daily_cap_usd = 0, no spend → daily_limit

async def test_monthly_counts_this_month_only(...)  # $50 on 30 Nov, $10 on 2 Dec, monthly cap 15
    # → None; add $6 on 15 Dec → monthly_limit, resets_at 2027-01-01, "(in 16 d 3 h)"

async def test_no_monthly_limit_by_default(...)  # default None, big spend under daily cap → None

async def test_disabled_comes_first(...)  # disabled_at set → code "account_disabled"

def test_with_contact(settings):  # admin_emails="boss@x.io"
    assert with_contact("X.", "daily_limit", settings) == "X. To raise it, contact boss@x.io."
    assert with_contact("X.", "account_disabled", settings) == "This account is disabled. Contact boss@x.io."
    assert with_contact("X.", "daily_limit", Settings()) == "X."

async def test_gateway_429_has_code_and_no_contact(client, agent_token, ...):  # over daily cap
    r = await client.post("/gateway/v1/messages", ...)
    assert r.status_code == 429 and r.headers["x-zerolag-limit"] == "daily_limit"
    assert "boss@x.io" not in r.text

async def test_builder_turn_shows_contact(...)  # builder cap reply ends "To raise it, contact boss@x.io."
async def test_routine_passes_limit_refusal_through(...)  # existing routine test, new wording
async def test_usage_today_reports_month(client, ...)
    body = (await client.get("/api/usage/today")).json()
    assert {"monthly_cap_usd", "month_spent_usd", "limit_message"} <= body.keys()
```

- [ ] **Step 2: Run** `uv run pytest tests/test_limits.py -v` — FAIL.
- [ ] **Step 3: Implement** `limits.py` changes, then move each caller listed under Files. Delegate: on 402/429 read `LIMIT_HEADER` from `exc.response.headers` and pass the sentence through `with_contact`. `/api/usage/today` adds `monthly_cap_usd` (str or null), `month_spent_usd`, `limit_message` (`with_contact(refusal.sentence, refusal.code, settings)` or null).
- [ ] **Step 4: Run** `scripts/check py` — PASS (fix every test that pinned the old sentences).
- [ ] **Step 5: Commit** `feat(limits): monthly limit, renewal times and the admin contact`.

---

### Task 5: Self-improvement ignores disabled accounts and limit refusals

**Files:**
- Modify: `services/zerolag/zerolag/autonomy/watcher.py:126-141` (`_projects`)
- Modify: `services/zerolag/zerolag/autonomy/collect.py:203-295` (`failed`)
- Test: `services/zerolag/tests/test_level8_disabled.py`

**Interfaces:**
- Consumes: `User.disabled_at`, `is_limit_refusal`.
- Produces: `_projects` leaves out projects whose owner has `disabled_at` set (join `Project` → `User`); a collected run/job whose error text `is_limit_refusal` is stored with `failed=False`.

- [ ] **Step 1: Write the failing tests**

```python
async def test_disabled_owner_not_watched(app, ...):  # autonomy on, owner disabled
    on, pending = await _projects(app)
    assert project_id not in on and project_id not in pending

async def test_limit_refused_run_not_a_failure(app, ...):  # employee job status "error", error = daily sentence
    await collect(app, project_id, NOW)
    assert (await window_stats(...)).failed == 0
```

- [ ] **Step 2: Run** `uv run pytest tests/test_level8_disabled.py -v` — FAIL.
- [ ] **Step 3: Implement.** Find the error text field on the agent run dict and on `AssistantJob` (the job's stored error) and apply `is_limit_refusal`.
- [ ] **Step 4: Run** `uv run pytest tests/test_level8_disabled.py tests/test_level8_collect.py -v` — PASS.
- [ ] **Step 5: Commit** `fix(level8): skip disabled accounts and don't count limit refusals as failures`.

---

### Task 6: Admin API

**Files:**
- Create: `services/zerolag/zerolag/accounts/admin_routes.py` (router prefix `/api/admin`), register in `app.py`
- Modify: `services/zerolag/zerolag/accounts/deps.py` (`require_admin`)
- Test: `services/zerolag/tests/test_admin_routes.py`

**Interfaces:**
- Consumes: Tasks 1–4 (`invites.*`, `end_sessions`, `limit` helpers, `spent_today`, `spent_this_month`, `effective_cap`, `monthly_cap`).
- Produces:
  - `async def require_admin(request, user = Depends(current_user)) -> User` — 403 `"Only admins can do that."`
  - `GET /api/admin/invites` → `{"invites": list_invites(...)}`; `POST /api/admin/invites {email}` → 201 the invite (email validated like `Credentials`; 400 `"Enter a valid email address."`); `DELETE /api/admin/invites/{email}` → 204, 404 `"That email isn't invited."`
  - `GET /api/admin/users` → `{"users": [{id, email, created_at, is_admin, is_founding_admin, disabled, daily_cap_usd, daily_cap_is_default, monthly_cap_usd, monthly_cap_is_default, spent_today_usd, spent_month_usd}]}` ordered by `created_at`.
  - `PATCH /api/admin/users/{id}` body (all optional): `is_admin: bool`, `disabled: bool`, `daily_cap_usd: Decimal | None`, `monthly_cap_usd: Decimal | None` (0 ≤ value ≤ 10000; `null` = default; field absent = unchanged). Returns the user row. Rules, checked before any write (all-or-nothing):
    - limit fields present and caller not founding → 403 `"Only founding admins can change spending limits."`
    - target is founding and `is_admin`/`disabled` present → 403 `"Founding admins can't be changed here."`
    - target is caller and `is_admin`/`disabled` present → 403 `"You can't change your own admin access or disable yourself."`
    - unknown id → 404 `"No such user."`
    - `disabled: true` sets `disabled_at` and calls `end_sessions`; `false` clears it.

- [ ] **Step 1: Write the failing tests**

```python
async def test_non_admin_gets_403(client_as_user): assert (await c.get("/api/admin/users")).status_code == 403
async def test_invite_add_list_remove(client_as_founder): ...  # POST " New@X.io " → listed as new@x.io, DELETE → gone, 404 on second DELETE
async def test_promoted_admin_cannot_touch_limits(client_as_promoted, db):
    r = await c.patch(f"/api/admin/users/{uid}", json={"is_admin": True, "daily_cap_usd": "50"})
    assert r.status_code == 403
    assert (await db.get(User, uid)).is_admin is False  # nothing applied
async def test_founder_sets_and_resets_limits(...)  # "50" then null → daily_cap_is_default True
async def test_cannot_disable_founder_or_self(...)
async def test_disable_signs_user_out(...)  # their cookie → 401 afterwards
async def test_promoted_admin_can_promote_and_disable_others(...)
```

- [ ] **Step 2: Run** `uv run pytest tests/test_admin_routes.py -v` — FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `scripts/check py` — PASS (incl. `test_commit_before_response.py`).
- [ ] **Step 5: Commit** `feat(admin): admin API for invites, admins, limits and disabled accounts`.

---

### Task 7: Studio Admin page and limit messages

**Files:**
- Create: `apps/studio/lib/data/admin.ts` (export from `lib/data/index.ts`)
- Create: `apps/studio/app/(studio)/settings/admin/page.tsx`
- Create: `apps/studio/components/studio/admin/invites-section.tsx`, `apps/studio/components/studio/admin/users-section.tsx`
- Modify: `apps/studio/lib/data/auth.ts` (`Me` fields; sign-in shows a 403's own sentence)
- Modify: `apps/studio/app/(studio)/settings/page.tsx` (an "Admin" link card when `me.is_admin`)
- Modify: `apps/studio/lib/data/usage.ts` and the Usage page (monthly figures; `limit_message` banner)
- Test: `apps/studio/tests/admin.test.tsx`

**Interfaces:**
- Consumes: Task 6 endpoints and Task 3/4 response fields.
- Produces: `listInvites()`, `addInvite(email)`, `removeInvite(email)`, `listUsers()`, `updateUser(id, patch)` with types `AdminInvite`, `AdminUser`, `AdminUserPatch` mirroring Task 6.

Page layout follows the spec's sketch: Invites (email field + Invite button; rows with invited date, "signed up"/"not yet", Remove) and Users (email, Admin switch or "Founder", today `$spent/$cap`, month `$spent/$cap` or `—`, Active/Disabled, Edit limits, Disable/Enable). Limits are read-only text unless `me.is_founding_admin`. Disable uses the existing `confirm-dialog.tsx`. Non-admins visiting `/settings/admin` see "Only admins can see this page." Errors show the API's sentence via `errorMessage`.

- [ ] **Step 1: Write the failing tests**

```tsx
it("hides limit editing from promoted admins", ...)   // me.is_founding_admin false → no "Edit limits" button
it("shows Founder and no Disable for founding admins", ...)
it("adds an invite and shows it as not yet signed up", ...)
it("asks before disabling and calls updateUser({disabled: true})", ...)
it("shows the disabled sentence on sign-in", ...)      // 403 detail rendered as is
```

- [ ] **Step 2: Run** `cd apps/studio && npx vitest run tests/admin.test.tsx` — FAIL.
- [ ] **Step 3: Implement.** Read `apps/studio/AGENTS.md` first. Reuse `PageHeader`, `Button`, `Input`, `Dialog`, `confirm-dialog`.
- [ ] **Step 4: Run** `scripts/check ui` — PASS.
- [ ] **Step 5: Commit** `feat(studio): Admin page for invites, admins, limits and disabled accounts`.

---

### Task 8: Hosting settings and docs

**Files:**
- Modify: `docker-compose.coolify.yml` (`ZEROLAG_ADMIN_EMAILS: ${ZEROLAG_ADMIN_EMAILS:-}`, `ZEROLAG_ADMIN_CONTACT_EMAIL: ${ZEROLAG_ADMIN_CONTACT_EMAIL:-}`, `ZEROLAG_DEFAULT_MONTHLY_CAP_USD: ${ZEROLAG_DEFAULT_MONTHLY_CAP_USD:-}`; `ZEROLAG_SIGNUP_EMAILS` becomes optional `:-` with the comment "seeds the invite list once per address")
- Modify: `docker-compose.yml` if it lists auth env, `.env.example`, `README.md` (invite/admin section)
- Test: `services/zerolag/tests/test_coolify_compose.py` (update the signup-email expectation; assert the three new keys)

- [ ] **Step 1:** Update `test_coolify_compose.py` expectations — run, FAIL.
- [ ] **Step 2:** Edit compose files, `.env.example`, README.
- [ ] **Step 3:** Run `scripts/check` — all PASS.
- [ ] **Step 4: Commit** `docs: admin settings for the hosted install`.

Deploy (only with the owner's go): set `ZEROLAG_ADMIN_EMAILS` and `ZEROLAG_ADMIN_CONTACT_EMAIL` to `aankit@sarathi.ai` in Coolify, push `main`, `POST /api/v1/deploy?uuid=…`, then check the 5 existing invites appear on the Admin page.
