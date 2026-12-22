"""The model adapter: one call, `complete(system, messages, tools) -> (blocks, usage, stop)`.

It speaks the Anthropic Messages API through the official SDK, always at Zerolag's model
gateway (the base URL `create_agent_app` gives it), with the agent's model token. Ported from
the chat/io skeleton's app/model.py unchanged.
"""

from dataclasses import dataclass, replace
from typing import Any

import anthropic
import httpx2

MAX_TOKENS = 4096


@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    truncated: bool = False  # the reply hit MAX_TOKENS and was cut off
    cost_usd: float | None = None  # what the gateway charged; None when it didn't say
    cost_known: bool = True  # false once any summed part had no cost

    def __add__(self, other: "Usage") -> "Usage":
        """Totals across turns; `truncated` is the later turn's. An unknown cost adds as
        nothing, and the total remembers it was incomplete."""
        costs = [c for c in (self.cost_usd, other.cost_usd) if c is not None]
        return Usage(
            self.input_tokens + other.input_tokens,
            self.output_tokens + other.output_tokens,
            other.truncated,
            sum(costs) if costs else None,
            self.cost_known and other.cost_known,
        )


class ModelError(Exception):
    """The model call failed. The message is safe to show and to store on the run.
    `retryable` says whether trying the same call again can help."""

    def __init__(
        self, message: str, *, status_code: int | None = None, retryable: bool = False
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retryable = retryable


def api_model_name(model: str) -> str:
    """`anthropic/claude-haiku-5-5` → `claude-haiku-5-5`; any other provider keeps the full id."""
    provider, _, name = model.partition("/")
    return name if provider == "anthropic" and name else model


def text_of(blocks: list[dict[str, Any]], stop_reason: str | None) -> str:
    """The reply's text; a reply with none is a ModelError."""
    text = "".join(b["text"] for b in blocks if b["type"] == "text").strip()
    if not text:
        raise ModelError(
            f"The model returned no text (stop reason: {stop_reason})."
        )  # not retryable
    return text


class Model:
    def __init__(
        self,
        model: str,
        api_key: str,
        base_url: str | None = None,
        http_client: httpx2.AsyncClient | None = None,
        max_retries: int = 2,
    ) -> None:
        self.model = model
        self._owns_http = http_client is None
        self._client = anthropic.AsyncAnthropic(
            api_key=api_key, base_url=base_url, http_client=http_client, max_retries=max_retries
        )

    async def complete(
        self,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        tool_choice: dict[str, Any] | None = None,
    ) -> tuple[list[dict[str, Any]], Usage, str | None]:
        """The reply's content blocks (text and tool_use only), its usage and stop reason.
        Without `tools` the request carries no tool fields at all."""
        extra: dict[str, Any] = {}
        if tools:
            extra["tools"] = tools
            if tool_choice:
                extra["tool_choice"] = tool_choice
        try:
            raw = await self._client.messages.with_raw_response.create(
                model=api_model_name(self.model),
                max_tokens=MAX_TOKENS,
                system=system,
                messages=messages,
                **extra,
            )
            reply = await raw.parse()
        except anthropic.APIStatusError as e:
            raise ModelError(
                f"The model call failed ({e.status_code}): {_message(e)}",
                status_code=e.status_code,
                retryable=_retryable(e),
            ) from e
        except anthropic.APIConnectionError as e:  # includes timeouts
            raise ModelError("The model couldn't be reached.", retryable=True) from e
        blocks: list[dict[str, Any]] = []
        for block in reply.content:
            if block.type == "text":
                blocks.append({"type": "text", "text": block.text})
            elif block.type == "tool_use":
                blocks.append(
                    {"type": "tool_use", "id": block.id, "name": block.name, "input": block.input}
                )
        usage = Usage(
            reply.usage.input_tokens,
            reply.usage.output_tokens,
            truncated=reply.stop_reason == "max_tokens",
            cost_usd=_cost(raw.headers.get("x-zerolag-cost-usd")),
        )
        usage = replace(usage, cost_known=usage.cost_usd is not None)
        return blocks, usage, reply.stop_reason

    async def close(self) -> None:
        if self._owns_http:
            await self._client.close()


def _message(e: anthropic.APIStatusError) -> str:
    body = e.body if isinstance(e.body, dict) else {}
    error = body.get("error") if isinstance(body.get("error"), dict) else {}
    return str(error.get("message") or e.message)


def _retryable(e: anthropic.APIStatusError) -> bool:
    """Rate limits and server errors, unless the gateway said not to retry (it does for
    daily-cap and share refusals)."""
    if e.response.headers.get("x-should-retry", "").lower() == "false":
        return False
    return e.status_code == 429 or e.status_code >= 500


def _cost(header: str | None) -> float | None:
    try:
        return float(header) if header is not None else None
    except ValueError:
        return None
