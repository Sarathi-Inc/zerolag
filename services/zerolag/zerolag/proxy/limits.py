import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from decimal import Decimal
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.accounts.admin import DISABLED, disabled_sentence
from zerolag.accounts.models import User
from zerolag.config import Settings
from zerolag.orgs.models import Organisation, OrgMember
from zerolag.proxy.metering import UsageEvent
from zerolag.proxy.tokens import AGENT_PURPOSES, SHARE_PURPOSES, ModelToken
from zerolag.runtime.models import AgentRuntime
from zerolag.sharing.models import ProjectShareSettings
from zerolag.tools.models import ToolEvent

_QUANTUM = Decimal("0.000001")

# The model gateway's 429 names the refusal's code in this header; the tool gateway's
# refusal body carries it as "code".
LIMIT_HEADER = "x-zerolag-limit"

LimitCode = Literal[
    "daily_limit",
    "monthly_limit",
    "agent_share_limit",
    "account_disabled",
    "helper_limit",
    "token_limit",
    "org_daily_limit",
    "org_monthly_limit",
]

_DAILY = "You've reached your daily spending limit of "
_MONTHLY = "You've reached your monthly spending limit of "
_SHARE = "Deployed agents have used their share of today's limit "
# A collaborator's own limit on one shared agent: theirs to see, never rewritten for them.
_HELPER = "This agent's helper allowance for today is used up."
# A personal token's own daily cap: the owner raises it on the token's page.
_TOKEN = "This token has reached its daily spending cap of "
# The organisation's totals: never its amount or spend, only when it renews.
_ORG_DAILY = "Your organisation has used its daily budget."
_ORG_MONTHLY = "Your organisation has used its monthly budget."
_ORG_ASK = "An admin of your organisation can ask Zerolag to raise it."
# Every refusal sentence starts with its prefix (the amounts and times come after).
_PREFIX_CODES: tuple[tuple[str, LimitCode], ...] = (
    (_DAILY, "daily_limit"),
    (_MONTHLY, "monthly_limit"),
    (_SHARE, "agent_share_limit"),
    (DISABLED, "account_disabled"),
    (_HELPER, "helper_limit"),
    (_TOKEN, "token_limit"),
    (_ORG_DAILY, "org_daily_limit"),
    (_ORG_MONTHLY, "org_monthly_limit"),
)
# Sentences stored before the admin page (run errors, feedback notes): recognised, never made.
_LEGACY_PREFIX_CODES: tuple[tuple[str, LimitCode], ...] = (
    ("Daily spend limit of $", "daily_limit"),
    ("Today's spend limit for deployed agents", "agent_share_limit"),
    ("You've reached today's spend limit of ", "daily_limit"),
)
_ALL_PREFIX_CODES = _PREFIX_CODES + _LEGACY_PREFIX_CODES
LIMIT_PREFIXES = tuple(prefix for prefix, _ in _ALL_PREFIX_CODES)

_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


@dataclass(frozen=True)
class Refusal:
    """Why spending is refused. `sentence` is the public form: never the contact email."""

    code: LimitCode
    sentence: str
    resets_at: datetime | None


def renews_in(at: datetime, now: datetime) -> str:
    """How long until `at`: "{d} d {h} h", "{h} h {m} m" or "{m} m", at least "1 m"."""
    minutes = max(int((at - now).total_seconds()) // 60, 1)
    days, rest = divmod(minutes, 24 * 60)
    hours, mins = divmod(rest, 60)
    if days:
        return f"{days} d {hours} h"
    if hours:
        return f"{hours} h {mins} m"
    return f"{mins} m"


def zone(tz: str | None) -> tzinfo:
    """The user's time zone, or UTC when none is set or the name is unknown."""
    if not tz:
        return UTC
    try:
        return ZoneInfo(tz)
    except (ZoneInfoNotFoundError, ValueError):
        return UTC


def midnight(day: date, tz: tzinfo) -> datetime:
    """Midnight at the start of `day` in `tz`, as a UTC time."""
    return datetime.combine(day, time(), tzinfo=tz).astimezone(UTC)


def day_bounds(now: datetime, tz: str | None = None) -> tuple[datetime, datetime]:
    """The user's day around `now`, midnight to midnight in their zone, as UTC times."""
    z = zone(tz)
    today = now.astimezone(z).date()
    return midnight(today, z), midnight(today + timedelta(days=1), z)


def month_bounds(now: datetime, tz: str | None = None) -> tuple[datetime, datetime]:
    """The user's month around `now`, from midnight on the 1st in their zone, as UTC times."""
    z = zone(tz)
    first = now.astimezone(z).date().replace(day=1)
    following = (
        first.replace(year=first.year + 1, month=1)
        if first.month == 12
        else first.replace(month=first.month + 1)
    )
    return midnight(first, z), midnight(following, z)


def _when(at: datetime, now: datetime, tz: str | None = None) -> str:
    """`00:00 IST on 16 Dec (in 3 h 12 m)`: the time in the user's zone, the same in every
    locale."""
    local = at.astimezone(zone(tz))
    month = _MONTHS[local.month - 1]
    return f"{local:%H:%M} {local.tzname()} on {local.day} {month} (in {renews_in(at, now)})"


def with_contact(sentence: str, code: str, settings: Settings) -> str:
    """The Studio's form of a refusal: who to ask, when a contact email is set."""
    if code == "account_disabled":
        return disabled_sentence(settings)
    if code in ("helper_limit", "token_limit"):  # the owner raises it, not the admin
        return sentence
    email = settings.contact_email()
    return f"{sentence} To raise it, contact {email}." if email else sentence


def is_limit_refusal(text: str | None) -> bool:
    """Whether `text` is a spending refusal (any of them, with or without the contact)."""
    return isinstance(text, str) and text.startswith(LIMIT_PREFIXES)


def limit_code(text: str | None) -> LimitCode | None:
    """The refusal's code from its sentence, or None when `text` isn't a refusal. For stored
    public sentences the Studio shows with the contact (`with_contact`)."""
    if isinstance(text, str):
        for prefix, code in _ALL_PREFIX_CODES:
            if text.startswith(prefix):
                return code
    return None


# What one of an agent's collaborators sees in place of the owner's spending refusal: never
# the owner's amount, renewal time or admin contact.
OWNER_LIMIT_MESSAGE = (
    "This agent's owner has reached their spending limit for today. Try again later."
)
# What a co-editor's own work (paid from their account) says when their limit refused it,
# read by the co-editor and the owner alike: neither sees the other's amount or contact. Not
# a refusal prefix, so the owner-limit redaction leaves it as it is.
COEDITOR_LIMIT_MESSAGE = (
    "The co-editor who started this has reached their own spending limit for today. "
    "Try again later."
)

# What someone's own test session of another person's agent says when their own limit refused
# it (a co-editor's, or a person's the agent is shared with for use): theirs, not the owner's,
# with no amount. Not a refusal prefix, so no redaction rewrites it again.
OWN_LIMIT_MESSAGE = (
    "You've reached your own spending limit for today. Try again tomorrow, or raise it in Usage."
)


# A refusal sentence anywhere in a text ("The model call failed (429): You've reached ..."),
# up to the end of its line or JSON string: a quote, backslash or newline ends it, so the
# same pattern is safe on raw JSON and event-stream text.
# The helper allowance's sentence is the collaborator's own, and the organisation's name no
# amount and are everyone's: left as they are.
_KEPT_PREFIXES = (_HELPER, _ORG_DAILY, _ORG_MONTHLY)
_REFUSAL_IN_TEXT = re.compile(
    "(?:"
    + "|".join(re.escape(p) for p in LIMIT_PREFIXES if p not in _KEPT_PREFIXES)
    + r')[^"\\\n]*'
)


_HELPER_IN_TEXT = re.compile(re.escape(_HELPER) + r'[^"\\\n]*')


def helper_refusal_in(text: str | None) -> str | None:
    """The helper allowance's refusal sentence inside `text` (an agent's run error), or None."""
    found = _HELPER_IN_TEXT.search(text) if isinstance(text, str) else None
    return found.group(0) if found else None


def for_collaborator(text: str | None) -> str | None:
    """`text` as one of the agent's collaborators sees it: any of the owner's spending
    refusals in it (any form, stored or new, alone or inside another sentence) becomes
    `OWNER_LIMIT_MESSAGE`; anything else is unchanged."""
    if not isinstance(text, str):
        return text
    return _REFUSAL_IN_TEXT.sub(OWNER_LIMIT_MESSAGE, text)


def for_coeditor(text: str | None) -> str | None:
    """`text` from a co-editor's own work (paid from their account): any spending refusal in
    it becomes `COEDITOR_LIMIT_MESSAGE`, so neither they nor the owner read the amount."""
    if not isinstance(text, str):
        return text
    return _REFUSAL_IN_TEXT.sub(COEDITOR_LIMIT_MESSAGE, text)


def for_own_session(text: str | None) -> str | None:
    """`text` from someone's own test session of another person's agent (paid from their own
    account): any spending refusal in it becomes `OWN_LIMIT_MESSAGE`."""
    if not isinstance(text, str):
        return text
    return _REFUSAL_IN_TEXT.sub(OWN_LIMIT_MESSAGE, text)


def _on_strings(value: Any, fn: Any) -> Any:
    if isinstance(value, str):
        return fn(value)
    if isinstance(value, list):
        return [_on_strings(v, fn) for v in value]
    if isinstance(value, dict):
        return {k: _on_strings(v, fn) for k, v in value.items()}
    return value


def json_for_collaborator(value: Any) -> Any:
    """`for_collaborator` on every string in a JSON value (an agent's reply, a run, a task)."""
    return _on_strings(value, for_collaborator)


def json_for_own_session(value: Any) -> Any:
    """`for_own_session` on every string in a JSON value."""
    return _on_strings(value, for_own_session)


def studio_sentence(text: str, settings: Settings) -> str:
    """A stored sentence as the Studio shows it: a spending refusal gains the contact."""
    code = limit_code(text)
    return text if code is None else with_contact(text, code, settings)


def effective_cap(user: User, settings: Settings) -> Decimal:
    if user.daily_cap_usd is not None:
        return user.daily_cap_usd
    return settings.default_daily_cap_usd


def monthly_cap(user: User, settings: Settings) -> Decimal | None:
    """The monthly spend limit, or None when there is none."""
    if user.monthly_cap_usd is not None:
        return user.monthly_cap_usd
    return settings.default_monthly_cap_usd


def agent_cap(cap: Decimal, settings: Settings) -> Decimal:
    """The part of the daily cap deployed agents may use."""
    return (cap * settings.agent_share_of_cap).quantize(Decimal("0.01"))


async def _spent_between(
    db: AsyncSession, owner_id: str, start: datetime, end: datetime
) -> Decimal:
    total = Decimal(0)
    for table in (UsageEvent, ToolEvent):
        part = await db.scalar(
            select(func.coalesce(func.sum(table.cost_usd), 0)).where(
                table.owner_id == owner_id,
                table.created_at >= start,
                table.created_at < end,
            )
        )
        total += Decimal(part)
    return total.quantize(_QUANTUM)


async def org_spent_between(
    db: AsyncSession, org_id: str, start: datetime, end: datetime
) -> Decimal:
    """Model plus tool spend of the organisation's current members, each from the time they
    joined it: a leaver's spend leaves with them and isn't added to their next organisation."""
    total = Decimal(0)
    for table in (UsageEvent, ToolEvent):
        part = await db.scalar(
            select(func.coalesce(func.sum(table.cost_usd), 0))
            .select_from(table)
            .join(OrgMember, OrgMember.user_id == table.owner_id)
            .where(
                OrgMember.org_id == org_id,
                table.created_at >= OrgMember.joined_at,
                table.created_at >= start,
                table.created_at < end,
            )
        )
        total += Decimal(part)
    return total.quantize(_QUANTUM)


async def _org_timezone(db: AsyncSession, org_id: str) -> str | None:
    return await db.scalar(select(Organisation.timezone).where(Organisation.id == org_id))


async def org_spent_today(db: AsyncSession, org_id: str, now: datetime) -> Decimal:
    """The organisation's spend since midnight in its own zone (UTC when none is set)."""
    tz = await _org_timezone(db, org_id)
    return await org_spent_between(db, org_id, *day_bounds(now, tz))


async def org_spent_this_month(db: AsyncSession, org_id: str, now: datetime) -> Decimal:
    """The organisation's spend since midnight on the 1st in its own zone."""
    tz = await _org_timezone(db, org_id)
    return await org_spent_between(db, org_id, *month_bounds(now, tz))


async def _org_refusal(db: AsyncSession, user: User, now: datetime) -> Refusal | None:
    """The person's organisation's daily, then monthly, total, when one is set and used up.
    Days are the organisation's; the renewal time is told in the person's own zone."""
    org = await db.scalar(
        select(Organisation)
        .join(OrgMember, OrgMember.org_id == Organisation.id)
        .where(OrgMember.user_id == user.id)
    )
    if org is None:
        return None
    checks = (
        (org.daily_cap_usd, day_bounds, "org_daily_limit", _ORG_DAILY),
        (org.monthly_cap_usd, month_bounds, "org_monthly_limit", _ORG_MONTHLY),
    )
    for cap, bounds, code, head in checks:
        if cap is None:
            continue
        start, end = bounds(now, org.timezone)
        if await org_spent_between(db, org.id, start, end) >= cap:
            when = _when(end, now, user.timezone)
            return Refusal(code, f"{head} It renews at {when}. {_ORG_ASK}", end)
    return None


async def spent_today(
    db: AsyncSession, owner_id: str, now: datetime, *, tz: str | None = None
) -> Decimal:
    """Model plus tool spend since midnight in the user's zone (`tz`, else UTC); both count
    toward the one daily cap."""
    return await _spent_between(db, owner_id, *day_bounds(now, tz))


async def spent_this_month(
    db: AsyncSession, owner_id: str, now: datetime, *, tz: str | None = None
) -> Decimal:
    """Model plus tool spend since midnight on the 1st of this month in the user's zone."""
    return await _spent_between(db, owner_id, *month_bounds(now, tz))


async def agent_spent_today(
    db: AsyncSession, owner_id: str, now: datetime, *, tz: str | None = None
) -> Decimal:
    """Model plus tool spend since midnight in the user's zone from deployed agents' and AI
    employees' tokens, leaving out collaborators' (the agent's helper allowance holds those)."""
    start, end = day_bounds(now, tz)
    total = Decimal(0)
    for table in (UsageEvent, ToolEvent):
        part = await db.scalar(
            select(func.coalesce(func.sum(table.cost_usd), 0))
            .select_from(table)
            .join(ModelToken, ModelToken.id == table.token_id)
            .where(
                table.owner_id == owner_id,
                ModelToken.purpose.in_(SHARE_PURPOSES),
                ModelToken.actor_user_id.is_(None),  # collaborators' tests: their allowance
                table.created_at >= start,
                table.created_at < end,
            )
        )
        total += Decimal(part)
    return total.quantize(_QUANTUM)


async def helper_allowance(db: AsyncSession, project_id: str, settings: Settings) -> Decimal:
    """What collaborators may cause on this agent per day: the owner's amount or the default."""
    row = await db.get(ProjectShareSettings, project_id)
    if row is not None and row.helper_allowance_usd is not None:
        return row.helper_allowance_usd
    return settings.helper_allowance_usd


async def _agent_ids(db: AsyncSession, project_id: str) -> list[str]:
    """The ids an agent's tokens carry: its project id, and its runtime id (case runs)."""
    runtime = await db.scalar(select(AgentRuntime.id).where(AgentRuntime.project_id == project_id))
    return [project_id] if runtime is None else [project_id, runtime]


async def _project_of(db: AsyncSession, agent_id: str) -> str:
    """The project behind a token's agent id (a runtime id or the project id itself)."""
    project_id = await db.scalar(select(AgentRuntime.project_id).where(AgentRuntime.id == agent_id))
    return project_id or agent_id


async def helper_spent_today(
    db: AsyncSession, agent_id: str, now: datetime, *, owner_id: str, tz: str | None = None
) -> Decimal:
    """Model plus tool spend since midnight in the owner's zone that collaborators caused on
    this agent (its project id): the owner's tokens that carry the agent and an actor."""
    start, end = day_bounds(now, tz)
    ids = await _agent_ids(db, agent_id)
    total = Decimal(0)
    for table in (UsageEvent, ToolEvent):
        part = await db.scalar(
            select(func.coalesce(func.sum(table.cost_usd), 0))
            .select_from(table)
            .join(ModelToken, ModelToken.id == table.token_id)
            .where(
                table.owner_id == owner_id,
                ModelToken.agent_id.in_(ids),
                ModelToken.actor_user_id.is_not(None),
                table.created_at >= start,
                table.created_at < end,
            )
        )
        total += Decimal(part)
    return total.quantize(_QUANTUM)


async def token_spent_today(
    db: AsyncSession, personal_token_id: str, now: datetime, tz: str | None
) -> Decimal:
    """Model plus tool spend since midnight in the owner's zone caused by one personal token's
    tasks (its jobs' model tokens)."""
    start, end = day_bounds(now, tz)
    total = Decimal(0)
    for table in (UsageEvent, ToolEvent):
        part = await db.scalar(
            select(func.coalesce(func.sum(table.cost_usd), 0))
            .select_from(table)
            .join(ModelToken, ModelToken.id == table.token_id)
            .where(
                ModelToken.personal_token_id == personal_token_id,
                table.created_at >= start,
                table.created_at < end,
            )
        )
        total += Decimal(part)
    return total.quantize(_QUANTUM)


async def token_refusal(
    db: AsyncSession, personal_token_id: str, user: User, settings: Settings, now: datetime
) -> Refusal | None:
    """Why this personal token's work may not spend now, or None: its own daily cap (never
    above the owner's) is reached. Days are the owner's."""
    from zerolag.outside.models import PersonalToken  # lazy: outside imports this module

    now = now.astimezone(UTC)
    token = await db.get(PersonalToken, personal_token_id)
    if token is None:
        return None
    tz = user.timezone
    cap = min(token.daily_cap_usd, effective_cap(user, settings))
    if await token_spent_today(db, personal_token_id, now, tz) >= cap:
        at = day_bounds(now, tz)[1]
        return Refusal("token_limit", f"{_TOKEN}${cap:.2f}. It renews at {_when(at, now, tz)}.", at)
    return None


async def limit_refusal(
    db: AsyncSession, user: User, settings: Settings, now: datetime
) -> Refusal | None:
    """Why this account may not spend now, or None: disabled, then the person's daily limit,
    then their monthly one, then their organisation's daily and monthly totals."""
    now = now.astimezone(UTC)
    if user.disabled_at is not None:
        return Refusal("account_disabled", DISABLED, None)
    tz = user.timezone
    cap = effective_cap(user, settings)
    if await spent_today(db, user.id, now, tz=tz) >= cap:
        at = day_bounds(now, tz)[1]
        when = _when(at, now, tz)
        return Refusal("daily_limit", f"{_DAILY}${cap:.2f}. It renews at {when}.", at)
    month = monthly_cap(user, settings)
    if month is not None and await spent_this_month(db, user.id, now, tz=tz) >= month:
        at = month_bounds(now, tz)[1]
        when = _when(at, now, tz)
        return Refusal("monthly_limit", f"{_MONTHLY}${month:.2f}. It renews at {when}.", at)
    return await _org_refusal(db, user, now)


async def limit_message(
    db: AsyncSession, user: User | None, settings: Settings, now: datetime
) -> str | None:
    """The Studio's refusal sentence (with the contact), or None when spending may go on."""
    if user is None:
        return None
    refusal = await limit_refusal(db, user, settings, now)
    return None if refusal is None else with_contact(refusal.sentence, refusal.code, settings)


async def spend_refusal(
    db: AsyncSession, token: ModelToken, user: User, settings: Settings, now: datetime
) -> Refusal | None:
    """Why this token may not spend now, or None. The account's limits come first, then
    the agents' share for agent tokens, then the agent's helper allowance for a
    collaborator's token, then a personal token's own cap. Days are the owner's (`user`, the token's owner)."""
    now = now.astimezone(UTC)
    tz = user.timezone
    if (refusal := await limit_refusal(db, user, settings, now)) is not None:
        return refusal
    if token.purpose in SHARE_PURPOSES:
        share = agent_cap(effective_cap(user, settings), settings)
        if await agent_spent_today(db, token.owner_id, now, tz=tz) >= share:
            at = day_bounds(now, tz)[1]
            return Refusal(
                "agent_share_limit",
                f"{_SHARE}(${share:.2f}). It renews at {_when(at, now, tz)}.",
                at,
            )
    if token.actor_user_id is not None and token.agent_id is not None:
        project_id = await _project_of(db, token.agent_id)
        allowance = await helper_allowance(db, project_id, settings)
        spent = await helper_spent_today(db, project_id, now, owner_id=token.owner_id, tz=tz)
        if spent >= allowance:
            at = day_bounds(now, tz)[1]
            when = _when(at, now, tz)
            return Refusal("helper_limit", f"{_HELPER} It renews at {when}.", at)
    if token.personal_token_id is not None:
        return await token_refusal(db, token.personal_token_id, user, settings, now)
    return None


async def requests_last_minute(
    db: AsyncSession,
    agent_id: str,
    now: datetime,
    *,
    outside: bool = False,
    owner_id: str | None = None,
) -> int:
    """Model calls in the last 60 s by one agent's tokens: its outside callers' jobs and its
    own work are counted apart (`outside`), so outside work can't use up the owner's own.
    With `owner_id`, only that person's tokens: each person using a shared AI employee has the
    limit to themselves."""
    mine = () if owner_id is None else (ModelToken.owner_id == owner_id,)
    count = await db.scalar(
        select(func.count())
        .select_from(UsageEvent)
        .join(ModelToken, ModelToken.id == UsageEvent.token_id)
        .where(
            *mine,
            UsageEvent.agent_id == agent_id,
            # test sessions share the id but not the limit
            ModelToken.purpose.in_(AGENT_PURPOSES),
            ModelToken.outside.is_(outside),
            UsageEvent.created_at > now - timedelta(seconds=60),
        )
    )
    return int(count or 0)


async def tool_calls_in_run(db: AsyncSession, token_id: str, run_id: str) -> int:
    """Tool calls that ran (refusals aside) for this token and run id."""
    count = await db.scalar(
        select(func.count())
        .select_from(ToolEvent)
        .where(
            ToolEvent.token_id == token_id,
            ToolEvent.run_id == run_id,
            ToolEvent.status != "refused",
        )
    )
    return int(count or 0)


# Both paths to the knowledge search (POST /knowledge/search and the knowledge_search tool)
# count against one budget, separate from the tool gateway's.
KNOWLEDGE_TOOLS = ("knowledge", "knowledge_search")
KNOWLEDGE_MINUTE_LIMIT = 120


async def knowledge_calls_last_minute(
    db: AsyncSession, owner_id: str, agent_id: str, *, outside: bool = False
) -> int:
    """Knowledge searches that ran in the last 60 s for one agent, over both paths and all
    of its tokens of one class (outside callers' jobs, or its own work). Refusals don't
    count."""
    return int(
        await db.scalar(
            select(func.count())
            .select_from(ToolEvent)
            .join(ModelToken, ModelToken.id == ToolEvent.token_id)
            .where(
                ToolEvent.owner_id == owner_id,
                ToolEvent.agent_id == agent_id,
                ModelToken.outside.is_(outside),
                ToolEvent.tool.in_(KNOWLEDGE_TOOLS),
                ToolEvent.status != "refused",
                ToolEvent.created_at > datetime.now(UTC) - timedelta(seconds=60),
            )
        )
        or 0
    )


async def tool_calls_last_minute(db: AsyncSession, token: ModelToken, now: datetime) -> int:
    """Tool calls that ran in the last 60 s: per agent for agent tokens (across all of that
    agent's tokens of the same class: outside callers' jobs, or its own work), per token
    otherwise. Refusals don't count, so a refused caller isn't
    locked out for longer than the window."""
    stmt = (
        select(func.count())
        .select_from(ToolEvent)
        .where(
            ToolEvent.owner_id == token.owner_id,
            ToolEvent.status != "refused",
            # Knowledge searches and app_run have their own budgets.
            ToolEvent.tool.not_in((*KNOWLEDGE_TOOLS, "app_run")),
            ToolEvent.created_at > now - timedelta(seconds=60),
        )
    )
    if token.purpose in AGENT_PURPOSES and token.agent_id is not None:
        stmt = stmt.join(ModelToken, ModelToken.id == ToolEvent.token_id).where(
            ToolEvent.agent_id == token.agent_id,
            ModelToken.purpose.in_(AGENT_PURPOSES),
            ModelToken.outside.is_(token.outside),
        )
    else:
        stmt = stmt.where(ToolEvent.token_id == token.id)
    return int(await db.scalar(stmt) or 0)
