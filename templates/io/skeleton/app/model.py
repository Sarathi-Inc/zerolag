"""The model adapter: one call, `complete(system, messages) -> (text, usage)`.

It speaks the Anthropic Messages API through the official SDK. `MODEL_BASE_URL` points it
at any compatible endpoint (a gateway, or Anthropic itself when unset).
"""

from dataclasses import dataclass
from typing import Any

import anthropic
import httpx2

MAX_TOKENS = 4096


@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    truncated: bool = False  # the reply hit MAX_TOKENS and was cut off


class ModelError(Exception):
    """The model call failed. The message is safe to show and to store on the run."""


def api_model_name(model: str) -> str:
    """`anthropic/claude-haiku-5-5` → `claude-haiku-5-5`; any other provider keeps the full id."""
    provider, _, name = model.partition("/")
    return name if provider == "anthropic" and name else model


class Model:
    def __init__(
        self,
        model: str,
        api_key: str,
        base_url: str | None = None,
        http_client: httpx2.AsyncClient | None = None,
    ) -> None:
        self.model = model
        self._owns_http = http_client is None
        self._client = anthropic.AsyncAnthropic(
            api_key=api_key, base_url=base_url, http_client=http_client
        )

    async def complete(self, system: str, messages: list[dict[str, Any]]) -> tuple[str, Usage]:
        try:
            reply = await self._client.messages.create(
                model=api_model_name(self.model),
                max_tokens=MAX_TOKENS,
                system=system,
                messages=messages,
            )
        except anthropic.APIStatusError as e:
            raise ModelError(f"The model call failed ({e.status_code}): {_message(e)}") from e
        except anthropic.APIConnectionError as e:
            raise ModelError("The model couldn't be reached.") from e
        text = "".join(block.text for block in reply.content if block.type == "text").strip()
        usage = Usage(
            reply.usage.input_tokens,
            reply.usage.output_tokens,
            truncated=reply.stop_reason == "max_tokens",
        )
        if not text:
            raise ModelError(f"The model returned no text (stop reason: {reply.stop_reason}).")
        return text, usage

    async def close(self) -> None:
        if self._owns_http:
            await self._client.close()


def _message(e: anthropic.APIStatusError) -> str:
    body = e.body if isinstance(e.body, dict) else {}
    error = body.get("error") if isinstance(body.get("error"), dict) else {}
    return str(error.get("message") or e.message)
