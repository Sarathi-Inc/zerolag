"""What the vendored search code reads from Zerolag's Settings, for a standalone agent.
The agent fills it from its own settings (SEARCH_PROVIDER, SEARXNG_URL, TAVILY_API_KEY)."""

from dataclasses import dataclass, field
from decimal import Decimal


class Secret:
    """A string kept out of reprs and logs (the part of pydantic's SecretStr search uses)."""

    def __init__(self, value: str = "") -> None:
        self._value = value

    def get_secret_value(self) -> str:
        return self._value

    def __repr__(self) -> str:
        return "Secret('**********')" if self._value else "Secret('')"


@dataclass(frozen=True)
class Settings:
    searxng_url: str = "http://searxng:8080"
    tavily_api_key: Secret = field(default_factory=Secret)
    tavily_cost_usd: Decimal = Decimal("0.008")
    search_provider: str = "searxng"  # or "tavily": Tavily only
