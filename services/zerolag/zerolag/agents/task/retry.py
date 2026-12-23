"""Retries for model calls: the only retry layer a task agent has (its Model is built with
`max_retries=0`). A port of the task template's `retry.py`, unchanged."""

import asyncio
import random
from collections.abc import Awaitable, Callable
from typing import Any

from zerolag.agents.model import ModelError, Usage

MODEL_ATTEMPTS = 5


def backoff(attempt: int) -> float:
    """Seconds to wait after failed attempt number `attempt` (1-based), with ±20% jitter."""
    return min(60, 2 * 2 ** (attempt - 1)) * random.uniform(0.8, 1.2)


async def with_model_retries[T](
    fn: Callable[[], Awaitable[T]], *, sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep
) -> T:
    """Call `fn` until it succeeds, up to MODEL_ATTEMPTS times; only retryable ModelErrors
    are tried again. The last ModelError is re-raised."""
    for attempt in range(1, MODEL_ATTEMPTS + 1):
        try:
            return await fn()
        except ModelError as e:
            if not e.retryable or attempt == MODEL_ATTEMPTS:
                raise
            await sleep(backoff(attempt))
    raise AssertionError("unreachable")


def cost_of(usage: Usage, prices: dict[str, Any] | None) -> float:
    """What a call cost: the gateway's figure when known, else priced from its tokens,
    else 0."""
    if usage.cost_usd is not None and usage.cost_known:
        return usage.cost_usd
    if prices:
        return (
            usage.input_tokens * prices["input_per_mtok"] / 1e6
            + usage.output_tokens * prices["output_per_mtok"] / 1e6
        )
    return 0.0
