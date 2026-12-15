import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.accounts.admin import DISABLED, disabled_sentence
from zerolag.accounts.models import User
from zerolag.config import Settings
from zerolag.proxy.metering import UsageEvent
from zerolag.proxy.tokens import AGENT_PURPOSES, SHARE_PURPOSES, ModelToken
from zerolag.tools.models import ToolEvent

_QUANTUM = Decimal("0.000001")

# The model gateway's 429 names the refusal's code in this header; the tool gateway's
# refusal body carries it as "code".
LIMIT_HEADER = "x-zerolag-limit"

LimitCode = Literal["daily_limit", "monthly_limit", "agent_share_limit", "account_disabled"]

_DAILY = "You've reached your daily spending limit of "
_MONTHLY = "You've reached your monthly spending limit of "
_SHARE = "Deployed agents have used their share of today's limit "
# Every refusal sentence starts with its prefix (the amounts and times come after).
_PREFIX_CODES: tuple[tuple[str, LimitCode], ...] = (
    (_DAILY, "daily_limit"),
    (_MONTHLY, "monthly_limit"),
    (_SHARE, "agent_share_limit"),
    (DISABLED, "account_disabled"),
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


def _when(at: datetime, now: datetime) -> str:
    """`00:00 UTC on 16 Dec (in 3 h 12 m)`, the same in every locale."""
    return f"00:00 UTC on {at.day} {_MONTHS[at.month - 1]} (in {renews_in(at, now)})"


def _next_day(now: datetime) -> datetime:
    return now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)


def _month_start(now: datetime) -> datetime:
    return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def _next_month(now: datetime) -> datetime:
    start = _month_start(now)
    return (
        start.replace(year=start.year + 1, month=1)
        if start.month == 12
        else start.replace(month=start.month + 1)
    )


def with_contact(sentence: str, code: str, settings: Settings) -> str:
    """The Studio's form of a refusal: who to ask, when a contact email is set."""
    if code == "account_disabled":
        return disabled_sentence(settings)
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


# A refusal sentence anywhere in a text ("The model call failed (429): You've reached ..."),
# up to the end of its line or JSON string: a quote, backslash or newline ends it, so the
# same pattern is safe on raw JSON and event-stream text.
_REFUSAL_IN_TEXT = re.compile(
    "(?:" + "|".join(re.escape(p) for p in LIMIT_PREFIXES) + r')[^"\\\n]*'
)


def for_collaborator(text: str | None) -> str | None:
    """`text` as one of the agent's collaborators sees it: any of the owner's spending
    refusals in it (any form, stored or new, alone or inside another sentence) becomes
    `OWNER_LIMIT_MESSAGE`; anything else is unchanged."""
    if not isinstance(text, str):
        return text
    return _REFUSAL_IN_TEXT.sub(OWNER_LIMIT_MESSAGE, text)


def json_for_collaborator(value: Any) -> Any:
    """`for_collaborator` on every string in a JSON value (an agent's reply, a run, a task)."""
    if isinstance(value, str):
        return for_collaborator(value)
    if isinstance(value, list):
        return [json_for_collaborator(v) for v in value]
    if isinstance(value, dict):
        return {k: json_for_collaborator(v) for k, v in value.items()}
    return value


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


async def spent_today(db: AsyncSession, owner_id: str, now: datetime) -> Decimal:
    """Model plus tool spend since 00:00 UTC; both count toward the one daily cap."""
    now = now.astimezone(UTC)
    end = _next_day(now)
    return await _spent_between(db, owner_id, end - timedelta(days=1), end)


async def spent_this_month(db: AsyncSession, owner_id: str, now: datetime) -> Decimal:
    """Model plus tool spend since 00:00 UTC on the 1st of this month."""
    now = now.astimezone(UTC)
    return await _spent_between(db, owner_id, _month_start(now), _next_month(now))


async def agent_spent_today(db: AsyncSession, owner_id: str, now: datetime) -> Decimal:
    """Model plus tool spend since 00:00 UTC from deployed agents' and AI employees' tokens."""
    now = now.astimezone(UTC)
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    end = start + timedelta(days=1)
    total = Decimal(0)
    for table in (UsageEvent, ToolEvent):
        part = await db.scalar(
            select(func.coalesce(func.sum(table.cost_usd), 0))
            .select_from(table)
            .join(ModelToken, ModelToken.id == table.token_id)
            .where(
                table.owner_id == owner_id,
                ModelToken.purpose.in_(SHARE_PURPOSES),
                table.created_at >= start,
                table.created_at < end,
            )
        )
        total += Decimal(part)
    return total.quantize(_QUANTUM)


async def limit_refusal(
    db: AsyncSession, user: User, settings: Settings, now: datetime
) -> Refusal | None:
    """Why this account may not spend now, or None: disabled, then the daily limit, then the
    monthly one."""
    now = now.astimezone(UTC)
    if user.disabled_at is not None:
        return Refusal("account_disabled", DISABLED, None)
    cap = effective_cap(user, settings)
    if await spent_today(db, user.id, now) >= cap:
        at = _next_day(now)
        return Refusal("daily_limit", f"{_DAILY}${cap:.2f}. It renews at {_when(at, now)}.", at)
    month = monthly_cap(user, settings)
    if month is not None and await spent_this_month(db, user.id, now) >= month:
        at = _next_month(now)
        return Refusal(
            "monthly_limit", f"{_MONTHLY}${month:.2f}. It renews at {_when(at, now)}.", at
        )
    return None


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
    the agents' share for agent tokens."""
    now = now.astimezone(UTC)
    if (refusal := await limit_refusal(db, user, settings, now)) is not None:
        return refusal
    if token.purpose in SHARE_PURPOSES:
        share = agent_cap(effective_cap(user, settings), settings)
        if await agent_spent_today(db, token.owner_id, now) >= share:
            at = _next_day(now)
            return Refusal(
                "agent_share_limit",
                f"{_SHARE}(${share:.2f}). It renews at {_when(at, now)}.",
                at,
            )
    return None


async def requests_last_minute(
    db: AsyncSession, agent_id: str, now: datetime, *, outside: bool = False
) -> int:
    """Model calls in the last 60 s by one agent's tokens: its outside callers' jobs and its
    own work are counted apart (`outside`), so outside work can't use up the owner's own."""
    count = await db.scalar(
        select(func.count())
        .select_from(UsageEvent)
        .join(ModelToken, ModelToken.id == UsageEvent.token_id)
        .where(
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
