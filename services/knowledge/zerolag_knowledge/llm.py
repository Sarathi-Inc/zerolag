"""Client for Zerolag's model gateway (Anthropic Messages format, one endpoint for every model)."""

from dataclasses import dataclass, field

import httpx

from zerolag_knowledge.config import KnowledgeSettings

COST_HEADER = "x-zerolag-cost-usd"


def _status_sentence(status: int) -> str:
    if status in (401, 403):
        return "The model gateway did not accept the token."
    if status == 429:
        return "The model gateway refused the request because a usage limit was reached."
    if status >= 500:
        return "The model gateway had a problem. Try again later."
    return "The model gateway could not run the request."


class LLMError(Exception):
    """Carries a plain sentence from the gateway, never a key, URL or header."""


@dataclass(frozen=True)
class LLMReply:
    text: str
    usage: dict = field(default_factory=dict)
    cost_usd: float = 0.0
    stop_reason: str | None = None


class LLM:
    def __init__(self, base_url: str | None = None, token: str | None = None, timeout: float = 90):
        settings = KnowledgeSettings()
        self.base_url = (base_url or settings.gateway_url).rstrip("/")
        self.token = token if token is not None else settings.gateway_token
        self._client = httpx.AsyncClient(timeout=timeout)

    async def complete(
        self,
        model: str,
        system: str,
        messages: list[dict],
        *,
        max_tokens: int,
        cache_system: bool = True,
    ) -> LLMReply:
        block: dict = {"type": "text", "text": system}
        if cache_system:
            block["cache_control"] = {"type": "ephemeral"}
        body = {"model": model, "max_tokens": max_tokens, "system": [block], "messages": messages}
        try:
            resp = await self._client.post(
                f"{self.base_url}/v1/messages", json=body, headers={"x-api-key": self.token}
            )
        except httpx.HTTPError as exc:
            raise LLMError("The model gateway could not be reached.") from exc
        if resp.status_code != 200:
            raise LLMError(_status_sentence(resp.status_code))
        data = resp.json()
        text = "".join(
            b.get("text", "") for b in data.get("content", []) if b.get("type") == "text"
        )
        try:
            cost = float(resp.headers.get(COST_HEADER, 0) or 0)
        except ValueError:
            cost = 0.0
        return LLMReply(
            text=text,
            usage=data.get("usage") or {},
            cost_usd=cost,
            stop_reason=data.get("stop_reason"),
        )

    async def aclose(self) -> None:
        await self._client.aclose()


class FakeLLM:
    """Test double: returns canned replies in order (or one `reply` for every call)."""

    def __init__(self, replies: list[str] | None = None, reply: str = "", cost_usd: float = 0.001):
        self.replies = list(replies or [])
        self.reply = reply
        self.cost_usd = cost_usd
        self.calls: list[dict] = []

    async def complete(
        self,
        model: str,
        system: str,
        messages: list[dict],
        *,
        max_tokens: int,
        cache_system: bool = True,
    ) -> LLMReply:
        self.calls.append(
            {"model": model, "system": system, "messages": messages, "max_tokens": max_tokens}
        )
        text = self.replies.pop(0) if self.replies else self.reply
        if isinstance(text, LLMReply):
            return text
        return LLMReply(text=text, usage={}, cost_usd=self.cost_usd)
