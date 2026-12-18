import hashlib
import secrets
from collections.abc import Awaitable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
from typing import Literal

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    false,
    select,
)
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from zerolag.db import Base
from zerolag.ids import new_id

PREFIX = "zlm_"
Purpose = Literal[
    "builder",
    "preview",
    "agent",
    "dev",
    "knowledge",
    "browser",
    "assistant",
    "assistant_outside",
    "employee",
    "memory",
    "judge",
    "improver",
]
# Tokens that act as one agent: gated, rate limited and counted per agent. `assistant` is the
# owner's Assistant (in-process only): its spend counts toward the owner's daily cap but not
# the deployed agents' share of it. `employee` is an AI employee's job (in-process only): it
# counts toward the agents' share, so a runaway routine can't use up the person's whole day.
# `assistant_outside` is the Assistant's outside task (a personal token's): it acts as the
# Assistant everywhere, but like every outside caller it spends from the agents' share.
AGENT_PURPOSES = ("agent", "assistant", "assistant_outside", "employee")
# Delegate's outside task: it never uses the owner's standing permissions ("always allow",
# saved logins), so each action it tries waits for a fresh approval.
OUTSIDE_DELEGATE = "assistant_outside"
# Purposes whose spend counts toward the agents' share of the daily cap.
SHARE_PURPOSES = ("agent", "assistant_outside", "employee")
# A builder token lives for one turn (it is revoked when the turn ends); this bounds the
# damage if one leaks or is never revoked. Far above the longest turn.
BUILDER_TOKEN_TTL = timedelta(minutes=15)
# A preview token lives for one case run inside a build (revoked when the run ends) and a
# build never outlasts BUILD_TIMEOUT, so it gets the same bound.
PREVIEW_TOKEN_TTL = BUILDER_TOKEN_TTL
# A `task` (long-running) agent's build runs up to 30 minutes on one builder token, and its
# test runs on preview tokens. Its tokens carry `long_running` (all of a task agent's tokens
# do), which is how the TTL tells the template apart.
TASK_BUILD_TOKEN_TTL = timedelta(minutes=35)
# A judge token lives for one judge call (it is revoked when the call ends).
JUDGE_TOKEN_TTL = timedelta(minutes=10)
# An improver token lives for one improver model call (it is revoked when the call ends).
IMPROVER_TOKEN_TTL = timedelta(minutes=10)
_TTL = {
    "builder": BUILDER_TOKEN_TTL,
    "preview": PREVIEW_TOKEN_TTL,
    "judge": JUDGE_TOKEN_TTL,
    "improver": IMPROVER_TOKEN_TTL,
}


def token_ttl(purpose: str, long_running: bool = False) -> timedelta | None:
    """How long a token of `purpose` is accepted after it was issued (None: until revoked)."""
    ttl = _TTL.get(purpose)
    if ttl is not None and long_running:
        return max(ttl, TASK_BUILD_TOKEN_TTL)
    return ttl


MAX_TOOL_CALLS = 1000


def _now() -> datetime:
    return datetime.now(UTC)


def hash_token(plaintext: str) -> str:
    return hashlib.sha256(plaintext.encode()).hexdigest()


class ModelToken(Base):
    __tablename__ = "model_tokens"
    __table_args__ = (
        CheckConstraint(
            "purpose IN ('builder','preview','agent','dev','knowledge','browser','assistant',"
            "'assistant_outside','employee','memory','judge','improver')",
            name="ck_model_tokens_purpose",
        ),
        Index("ix_model_tokens_agent_id_actor_user_id", "agent_id", "actor_user_id"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: new_id("mtk"))
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    agent_id: Mapped[str | None] = mapped_column(String, default=None)
    # The collaborator this token's spend is attributed to (None: the owner's own).
    actor_user_id: Mapped[str | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), default=None
    )
    # The personal token whose task this token's spend serves (counted toward its own cap).
    personal_token_id: Mapped[str | None] = mapped_column(
        ForeignKey("personal_tokens.id", ondelete="SET NULL"), default=None, index=True
    )
    purpose: Mapped[Purpose] = mapped_column(String)
    name: Mapped[str] = mapped_column(String)
    token_hash: Mapped[str] = mapped_column(String, unique=True)
    prefix: Mapped[str] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    # Built-in tools a preview/agent token may call (null: none). Dev tokens may call every
    # tool and builder tokens none, whatever this holds; see may_use_tool.
    tools: Mapped[list[str] | None] = mapped_column(JSON, default=None)
    # Tool calls one run may make (null: the gateway default). Long-running (task) agents get
    # higher per-minute model and tool limits.
    max_tool_calls: Mapped[int | None] = mapped_column(Integer, default=None)
    long_running: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    # An outside caller's job (a key's or a personal token's task, and its browser runs): an
    # agent's per-minute counts are kept apart for outside and own work, so outside callers
    # can't use up the owner's own budget.
    outside: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    # A hard end for this one token (a browser run's token: its minutes plus 5; a saved test
    # run's), replacing the purpose's TTL. Null: the purpose's TTL.
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)

    def may_use_tool(self, name: str) -> bool:
        if self.purpose == "dev":
            return True
        if self.purpose in ("preview", *AGENT_PURPOSES):
            return isinstance(self.tools, list) and name in self.tools
        return False


# The personal token whose work runs in this task (`acting_for`): a model token issued without
# an explicit `personal_token_id` carries it, so that work counts toward the token's own cap.
# Set only inside work a token started (its test runs, improvements, team builds, previews).
_acting_token: ContextVar[str | None] = ContextVar("zerolag_acting_token", default=None)


@contextmanager
def acting_for(personal_token_id: str | None) -> Iterator[None]:
    """Model tokens issued inside (and in tasks started inside) carry `personal_token_id`;
    None changes nothing."""
    if personal_token_id is None:
        yield
        return
    reset = _acting_token.set(personal_token_id)
    try:
        yield
    finally:
        _acting_token.reset(reset)


def token_kw(personal_token_id: str | None) -> dict[str, str]:
    """`personal_token_id=…` for work a personal token starts; nothing for the Studio's, whose
    calls stay as they were."""
    return {"personal_token_id": personal_token_id} if personal_token_id is not None else {}


async def run_acting_for[T](personal_token_id: str | None, work: Awaitable[T]) -> T:
    """`work` awaited `acting_for` the token: for a background task a token started."""
    with acting_for(personal_token_id):
        return await work


async def issue_token(
    db: AsyncSession,
    owner_id: str,
    purpose: str,
    name: str,
    agent_id: str | None = None,
    tools: list[str] | None = None,
    max_tool_calls: int | None = None,
    long_running: bool = False,
    expires_at: datetime | None = None,
    outside: bool = False,
    actor_user_id: str | None = None,
    personal_token_id: str | None = None,
) -> tuple[str, ModelToken]:
    """Issue a token. All of one agent's tokens must carry the same long_running flag: the
    limit is read per token but the per-minute counts are per agent."""
    if max_tool_calls is not None and (
        isinstance(max_tool_calls, bool)
        or not isinstance(max_tool_calls, int)
        or not 1 <= max_tool_calls <= MAX_TOOL_CALLS
    ):
        raise ValueError(f"max_tool_calls must be a whole number from 1 to {MAX_TOOL_CALLS}.")
    plaintext = PREFIX + secrets.token_urlsafe(32)
    row = ModelToken(
        owner_id=owner_id,
        agent_id=agent_id,
        purpose=purpose,
        tools=list(tools) if tools is not None else None,
        max_tool_calls=max_tool_calls,
        long_running=long_running,
        expires_at=expires_at,
        outside=outside,
        actor_user_id=actor_user_id,
        personal_token_id=personal_token_id or _acting_token.get(),
        name=name,
        token_hash=hash_token(plaintext),
        prefix=plaintext[:12],
    )
    db.add(row)
    await db.flush()
    return plaintext, row


# The longest a token whose purpose has a default lifetime may live with its own end
# (a saved test run's preview token, at most 6 hours).
MAX_OWN_LIFETIME = timedelta(hours=6)


async def authenticate(db: AsyncSession, plaintext: str) -> ModelToken | None:
    """Internal proxy path: look a token up by hash. Not for user-facing routes."""
    if not plaintext.startswith(PREFIX):
        return None
    row = await db.scalar(select(ModelToken).where(ModelToken.token_hash == hash_token(plaintext)))
    if row is None or row.revoked_at is not None:
        return None
    if row.expires_at is not None:
        # A token with its own end (a browser run's, a saved test run's) lives until then,
        # whatever its purpose's default lifetime, but a purpose that has a default lifetime
        # never lives longer than MAX_OWN_LIFETIME, whatever end it was given.
        if row.expires_at <= _now():
            return None
        capped = token_ttl(row.purpose, row.long_running) is not None
        if capped and row.created_at < _now() - MAX_OWN_LIFETIME:
            return None
    else:
        ttl = token_ttl(row.purpose, row.long_running)
        if ttl is not None and row.created_at < _now() - ttl:
            return None
    row.last_used_at = _now()
    await db.flush()
    return row
