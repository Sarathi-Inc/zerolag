from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, Numeric, String
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from zerolag.db import Base
from zerolag.ids import new_id
from zerolag.models_catalog.catalog import ModelInfo
from zerolag.proxy.tokens import ModelToken

_MTOK = Decimal(1_000_000)
_WRITE_5M = Decimal("1.25")
_WRITE_1H = Decimal(2)
_QUANTUM = Decimal("0.000001")


def _now() -> datetime:
    return datetime.now(UTC)


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_5m_tokens: int = 0
    cache_write_1h_tokens: int = 0

    @classmethod
    def from_anthropic(cls, usage: dict) -> "Usage":
        total_write = usage.get("cache_creation_input_tokens") or 0
        split = usage.get("cache_creation")
        if isinstance(split, dict):
            write_5m = split.get("ephemeral_5m_input_tokens") or 0
            write_1h = split.get("ephemeral_1h_input_tokens") or 0
        else:
            write_5m, write_1h = total_write, 0
        return cls(
            input_tokens=usage.get("input_tokens") or 0,
            output_tokens=usage.get("output_tokens") or 0,
            cache_read_tokens=usage.get("cache_read_input_tokens") or 0,
            cache_write_5m_tokens=write_5m,
            cache_write_1h_tokens=write_1h,
        )


def cost_usd(model: ModelInfo, u: Usage, fee_multiplier: Decimal = Decimal(1)) -> Decimal:
    in_price, out_price = model.input_per_mtok, model.output_per_mtok
    cache_read_price = model.cache_read_per_mtok
    prompt_total = (
        u.input_tokens + u.cache_read_tokens + u.cache_write_5m_tokens + u.cache_write_1h_tokens
    )
    if model.long_context and prompt_total > model.long_context.threshold_tokens:
        lc = model.long_context
        in_price, out_price = lc.input_per_mtok, lc.output_per_mtok
        if lc.cache_read_per_mtok is not None:
            cache_read_price = lc.cache_read_per_mtok
    total = (
        (
            u.input_tokens * in_price
            + u.cache_write_5m_tokens * in_price * _WRITE_5M
            + u.cache_write_1h_tokens * in_price * _WRITE_1H
            + u.cache_read_tokens * cache_read_price
            + u.output_tokens * out_price
        )
        / _MTOK
        * fee_multiplier
    )
    return total.quantize(_QUANTUM, rounding=ROUND_HALF_UP)


class UsageEvent(Base):
    __tablename__ = "usage_events"
    __table_args__ = (Index("ix_usage_events_owner_id_created_at", "owner_id", "created_at"),)

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: new_id("use"))
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    agent_id: Mapped[str | None] = mapped_column(String, default=None, index=True)
    token_id: Mapped[str] = mapped_column(ForeignKey("model_tokens.id", ondelete="CASCADE"))
    model_id: Mapped[str] = mapped_column(String)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cache_read_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cache_write_5m_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cache_write_1h_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6))
    status_code: Mapped[int] = mapped_column(Integer)
    latency_ms: Mapped[int] = mapped_column(Integer)
    streamed: Mapped[bool] = mapped_column(Boolean)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, index=True)


async def record(
    db: AsyncSession,
    *,
    token: ModelToken,
    model: ModelInfo,
    usage: Usage,
    status_code: int,
    latency_ms: int,
    streamed: bool,
) -> UsageEvent:
    event = UsageEvent(
        owner_id=token.owner_id,
        agent_id=token.agent_id,
        token_id=token.id,
        model_id=model.id,
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        cache_read_tokens=usage.cache_read_tokens,
        cache_write_5m_tokens=usage.cache_write_5m_tokens,
        cache_write_1h_tokens=usage.cache_write_1h_tokens,
        cost_usd=cost_usd(model, usage),
        status_code=status_code,
        latency_ms=latency_ms,
        streamed=streamed,
    )
    db.add(event)
    await db.flush()
    return event
