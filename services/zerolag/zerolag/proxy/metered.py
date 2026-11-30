"""A checked gateway call and its exactly-once usage recording, shared by both wires."""

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

import anyio
import httpx
from fastapi import Request
from fastapi.responses import StreamingResponse

from zerolag.accounts.models import User
from zerolag.models_catalog.catalog import ModelInfo
from zerolag.models_catalog.routing import Route
from zerolag.proxy.metering import Usage, estimate_usage, record
from zerolag.proxy.tokens import ModelToken

log = logging.getLogger(__name__)

UNREACHABLE = "Could not reach the model provider"

# Non-stream upstream bound: longer than the 600s request timeout, so it only catches a hang.
UPSTREAM_BOUND_S = 630


@dataclass
class Checked:
    token: ModelToken
    user: User
    model: ModelInfo
    route: Route
    body: bytes
    parsed: dict


def estimate(parsed: dict, output_chars: int) -> Usage:
    """An estimate is never $0: at least one input token."""
    usage = estimate_usage(parsed, output_chars)
    usage.input_tokens = max(usage.input_tokens, 1)
    return usage


# Raised before the request left zerolag: the provider never saw it, so nothing to bill.
_NEVER_SENT = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)


def may_have_reached_provider(exc: httpx.HTTPError) -> bool:
    return not isinstance(exc, _NEVER_SENT)


async def record_upstream_failure(
    request: Request, checked: Checked, started: float, *, streamed: bool, billable: bool
) -> None:
    """A 502 with no reply: an estimate if the provider may have billed it, else zero usage."""
    if billable:
        usage = estimate(checked.parsed, 0)
        await record_fresh(request, checked, usage, 502, started, streamed=streamed, estimated=True)
    else:
        await record_fresh(request, checked, Usage(), 502, started, streamed=streamed)


_RUNNING: set[asyncio.Task] = set()


async def run_to_completion[T](work: Callable[[], Awaitable[T]]) -> T:
    """Run `work` to the end even if the request is cancelled, so its recording can't be skipped.

    The anyio shield stops anyio cancellation (Starlette task groups); the separate task stops
    native ``task.cancel()``, which anyio's shield does not intercept.
    """
    task = asyncio.ensure_future(work())
    _RUNNING.add(task)
    task.add_done_callback(_RUNNING.discard)
    with anyio.CancelScope(shield=True):
        return await asyncio.shield(task)


async def record_fresh(
    request: Request,
    checked: Checked,
    usage: Usage,
    status_code: int,
    started: float,
    *,
    streamed: bool,
    estimated: bool = False,
) -> str | None:
    """Record and commit in a new session, before the response is sent. Never raises.

    Returns the recorded cost as a decimal string, or None if recording failed.
    """
    try:
        async with request.app.state.sessionmaker() as session:
            event = await record(
                session,
                token=checked.token,
                model=checked.model,
                usage=usage,
                status_code=status_code,
                latency_ms=int((time.monotonic() - started) * 1000),
                streamed=streamed,
                estimated=estimated,
                fee_multiplier=checked.route.provider.fee_multiplier,
            )
            cost = f"{event.cost_usd:f}"
            await session.commit()
            return cost
    except Exception as exc:  # noqa: BLE001 - never raise out of cleanup
        log.error("failed to record usage event: %s", type(exc).__name__)
    return None


COST_HEADER = "x-zerolag-cost-usd"


def with_cost(headers: dict[str, str], cost: str | None) -> dict[str, str]:
    """Add the cost header (non-streamed metered responses only)."""
    return {**headers, COST_HEADER: cost} if cost is not None else headers


def stream_finisher(
    close_upstream: Callable[[], Awaitable[None]], record_usage: Callable[[], Awaitable[None]]
) -> Callable[[], Awaitable[None]]:
    """A finish() that closes upstream and records exactly once, shielded and bounded."""
    done = False

    async def finish() -> None:
        nonlocal done
        if done:
            return
        done = True
        with anyio.CancelScope(shield=True), anyio.move_on_after(10) as scope:
            try:
                await close_upstream()
            except Exception:  # noqa: BLE001
                log.warning("closing upstream stream failed")
            await record_usage()
        if scope.cancelled_caught:
            log.error("stream cleanup timed out")

    return finish


class MeteredStream(StreamingResponse):
    """Owns the body iterator's lifetime: Starlette never closes it when send() is cancelled."""

    def __init__(self, content, finish, **kwargs) -> None:
        super().__init__(content, **kwargs)
        self._finish = finish

    async def __call__(self, scope, receive, send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            with anyio.CancelScope(shield=True):
                try:
                    await self.body_iterator.aclose()
                except Exception:  # noqa: BLE001
                    log.warning("closing stream body failed")
                await self._finish()  # covers a generator that never started
